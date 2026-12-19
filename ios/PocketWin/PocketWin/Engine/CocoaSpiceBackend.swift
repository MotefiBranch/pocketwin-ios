#if POCKETWIN_EMBEDDED_QEMU
import CocoaSpiceNoUsb
import CocoaSpiceRenderer
import Foundation
import MetalKit
import Network
import SwiftUI

final class SpiceMetalViewContainer: UIView {
    let mtkView = MTKView()
    private(set) var renderer: CSMetalRenderer?
    private weak var boundDisplay: CSDisplay?

    /// Touch callbacks deliver positions in guest framebuffer pixels.
    var onTouchDown: (@MainActor (CGPoint) -> Void)?
    var onTouchMove: (@MainActor (CGPoint) -> Void)?
    var onTouchUp: (@MainActor (CGPoint) -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .black
        isMultipleTouchEnabled = false
        mtkView.translatesAutoresizingMaskIntoConstraints = false
        mtkView.device = MTLCreateSystemDefaultDevice()
        mtkView.isPaused = false
        mtkView.enableSetNeedsDisplay = false
        mtkView.isUserInteractionEnabled = false
        addSubview(mtkView)
        NSLayoutConstraint.activate([
            mtkView.topAnchor.constraint(equalTo: topAnchor),
            mtkView.bottomAnchor.constraint(equalTo: bottomAnchor),
            mtkView.leadingAnchor.constraint(equalTo: leadingAnchor),
            mtkView.trailingAnchor.constraint(equalTo: trailingAnchor)
        ])
        let renderer = CSMetalRenderer(metalKitView: mtkView)
        renderer.changeUpscaler(.linear, downscaler: .linear)
        mtkView.delegate = renderer
        self.renderer = renderer
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        updateViewport()
    }

    func attach(display: CSDisplay?) {
        if boundDisplay === display { return }
        if let old = boundDisplay, let renderer {
            old.removeRenderer(renderer)
        }
        boundDisplay = display
        if let display, let renderer {
            display.addRenderer(renderer)
        }
        updateViewport()
    }

    /// Guest framebuffer drawn 1:1 in drawable pixels, centred. The touch
    /// mapping below inverts exactly this transform.
    private func updateViewport() {
        guard let renderer, let display = boundDisplay else { return }
        let ds = mtkView.drawableSize
        let gs = display.displaySize
        guard ds.width > 0, ds.height > 0, gs.width > 0, gs.height > 0 else { return }
        let scale: CGFloat = 1.0
        let origin = CGPoint(x: (ds.width - gs.width * scale) / 2.0,
                             y: (ds.height - gs.height * scale) / 2.0)
        renderer.viewportScale = scale
        renderer.viewportOrigin = origin
    }

    private func guestPoint(for touch: UITouch) -> CGPoint? {
        guard let display = boundDisplay, let renderer else { return nil }
        let gs = display.displaySize
        let b = mtkView.bounds.size
        let ds = mtkView.drawableSize
        guard gs.width > 0, gs.height > 0, b.width > 0, b.height > 0, ds.width > 0, ds.height > 0 else { return nil }
        let p = touch.location(in: mtkView)
        let px = CGPoint(x: p.x * ds.width / b.width, y: p.y * ds.height / b.height)
        let scale = max(renderer.viewportScale, 0.001)
        let origin = renderer.viewportOrigin
        let g = CGPoint(x: (px.x - origin.x) / scale, y: (px.y - origin.y) / scale)
        return CGPoint(x: min(max(g.x, 0), gs.width - 1), y: min(max(g.y, 0), gs.height - 1))
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let t = touches.first, let p = guestPoint(for: t) else { return }
        onTouchDown?(p)
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let t = touches.first, let p = guestPoint(for: t) else { return }
        onTouchMove?(p)
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let t = touches.first, let p = guestPoint(for: t) else { return }
        onTouchUp?(p)
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let t = touches.first, let p = guestPoint(for: t) else { return }
        onTouchUp?(p)
    }

    deinit {
        if let display = boundDisplay, let renderer {
            display.removeRenderer(renderer)
        }
    }
}

struct SpiceMetalDisplayView: UIViewRepresentable {
    let display: CSDisplay?
    var onTouchDown: (@MainActor (CGPoint) -> Void)?
    var onTouchMove: (@MainActor (CGPoint) -> Void)?
    var onTouchUp: (@MainActor (CGPoint) -> Void)?

    func makeUIView(context: Context) -> SpiceMetalViewContainer {
        let view = SpiceMetalViewContainer(frame: .zero)
        wire(view)
        view.attach(display: display)
        return view
    }

    func updateUIView(_ uiView: SpiceMetalViewContainer, context: Context) {
        wire(uiView)
        uiView.attach(display: display)
    }

    private func wire(_ view: SpiceMetalViewContainer) {
        view.onTouchDown = onTouchDown
        view.onTouchMove = onTouchMove
        view.onTouchUp = onTouchUp
    }
}

@MainActor
final class CocoaSpiceQEMUBackend: NSObject, VMBackend, ObservableObject {
    @Published private(set) var state: VMRunState = .stopped {
        didSet { onStateChange?(state) }
    }
    @Published private(set) var statusLog: [String] = []
    @Published private var primaryDisplay: CSDisplay?

    var onStateChange: ((VMRunState) -> Void)?
    var onLogAppend: ((String) -> Void)?

    private let qemuHost = PocketWinQEMUHost()
    private var spiceConnection: CSConnection?
    private var spiceInput: CSInput?
    private var spiceSocketURL: URL?
    private var qmpSocketURL: URL?
    private var currentButtonMask: CSInputButton = []

    var displayView: AnyView {
        AnyView(SpiceMetalDisplayView(
            display: primaryDisplay,
            onTouchDown: { [weak self] p in self?.sendTouchDown(at: p) },
            onTouchMove: { [weak self] p in self?.sendTouchMove(to: p) },
            onTouchUp: { [weak self] p in self?.sendTouchUp(at: p) }
        ))
    }

    func start(config: VMConfiguration) async throws {
        guard FileManager.default.fileExists(atPath: config.baseImageURL.path) else {
            let msg = "Missing base OS image at \(config.baseImageURL.path)"
            state = .error(msg)
            throw NSError(domain: "com.pocketwin.vm", code: 404, userInfo: [NSLocalizedDescriptionKey: msg])
        }

        state = .booting
        appendLog("[QEMU] Preparing SPICE & QMP sockets...")

        let tmpDir = FileManager.default.temporaryDirectory
        let sessionTag = UUID().uuidString.prefix(6)
        // UNIX sun_path is capped (~104 bytes incl. NUL). QEMU binds relative to its
        // CWD (the tmp dir set by PocketWinQEMUHost before qemu_init), but the app's
        // SPICE/QMP clients connect by absolute path, and the iOS container prefix is
        // already ~89 bytes, so keep the file names tiny: 89 + 13 = 102.
        let spiceName = "s-\(sessionTag).sock"
        let qmpName = "q-\(sessionTag).sock"
        let spiceURL = tmpDir.appendingPathComponent(spiceName)
        let qmpURL = tmpDir.appendingPathComponent(qmpName)
        try? FileManager.default.removeItem(at: spiceURL)
        try? FileManager.default.removeItem(at: qmpURL)
        self.spiceSocketURL = spiceURL
        self.qmpSocketURL = qmpURL

        let spiceMain = CSMain.shared
        spiceMain.spiceSetDebug(false)
        spiceMain.logHandler = { [weak self] line in
            Task { @MainActor in
                self?.appendLog("[SPICE] \(line.trimmingCharacters(in: .newlines))")
            }
        }
        if !spiceMain.running && !spiceMain.spiceStart() {
            appendLog("[SPICE] Warning: CSMain failed to start worker thread.")
        }

        var args = QEMUCommandLineBuilder.buildArguments(for: config)
        if let qemuShareDir = Bundle.main.url(forResource: "qemu", withExtension: nil)?.path {
            args.insert(contentsOf: ["-L", qemuShareDir], at: 0)
        }
        args.append(contentsOf: [
            // gl=off must be explicit: the iOS SPICE early-init parses the "gl"
            // option with qapi_bool_parse() and dereferences a NULL when it is
            // absent, which faults before qemu_init ever returns.
            "-spice", "unix=on,addr=\(spiceName),disable-ticketing=on,gl=off",
            "-qmp", "unix:\(qmpName),server=on,wait=off",
            "-device", "virtio-serial-pci",
            "-chardev", "spicevmc,id=vdagent,name=vdagent",
            "-device", "virtserialport,chardev=vdagent,name=com.redhat.spice.0",
            "-audiodev", "spice,id=snd0",
            "-device", "intel-hda",
            "-device", "hda-duplex,audiodev=snd0"
        ])

        var env: [String: String] = [
            "HOME": FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].path,
            "ANGLE_DEFAULT_PLATFORM": "metal",
            "XDG_RUNTIME_DIR": tmpDir.path
        ]
        let dxmtURL = Bundle.main.bundleURL
            .appendingPathComponent("Frameworks", isDirectory: true)
            .appendingPathComponent("dxmt-native.framework/dxmt-native")
        if FileManager.default.fileExists(atPath: dxmtURL.path) {
            env["NPT_D3D11_LIBRARY_PATH"] = dxmtURL.path
            env["NPT_D3D12_LIBRARY_PATH"] = dxmtURL.path
            env["NPT_DXGI_LIBRARY_PATH"] = dxmtURL.path
            env["NPT_BACKEND"] = "dxmt"
            appendLog("[QEMU] DXMT backend enabled (Neptune/Triton DX11 -> Metal).")
        }

        appendLog("[QEMU] Launching x86_64 guest (\(config.memoryMB) MB, JIT=\(config.jitActive))")

        try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
            qemuHost.start(withArguments: args, environment: env, onExit: { [weak self] exitCode, errMsg in
                Task { @MainActor in
                    guard let self else { return }
                    if let errMsg {
                        self.appendLog("[QEMU] Exit \(exitCode): \(errMsg)")
                        self.state = .error(errMsg)
                    } else {
                        self.appendLog("[QEMU] Exited cleanly (\(exitCode)).")
                        self.state = .stopped
                    }
                    self.cleanupSockets()
                }
            }, completion: { error in
                if let error {
                    continuation.resume(throwing: error)
                } else {
                    continuation.resume()
                }
            })
        }

        // Retry connecting SPICE briefly until QEMU opens the Unix socket
        for _ in 0..<25 {
            if FileManager.default.fileExists(atPath: spiceURL.path) {
                let conn = CSConnection(unixSocketFile: spiceURL)
                conn.delegate = self
                conn.audioEnabled = true
                if conn.connect() {
                    self.spiceConnection = conn
                    break
                }
            }
            try? await Task.sleep(nanoseconds: 150_000_000)
        }
    }

    func stop() async {
        appendLog("[QEMU] Sending QMP quit command...")
        sendQMPCommand("{\"execute\":\"qmp_capabilities\"}\n{\"execute\":\"quit\"}\n")
        spiceConnection?.disconnect()
        spiceConnection = nil
        primaryDisplay = nil
        spiceInput = nil
        state = .stopped
    }

    func sendKeyPress(scancode: UInt16, down: Bool) {
        guard let input = spiceInput else { return }
        var code = Int32(scancode)
        if (code & 0xFF00) == 0xE000 {
            code = 0x100 | (code & 0xFF)
        }
        input.send(down ? .press : .release, code: code)
    }

    func sendMouseMove(dx: Int, dy: Int) {
        guard let input = spiceInput else { return }
        if !input.serverModeCursor {
            input.requestMouseMode(true)
        }
        input.sendMouseMotion(currentButtonMask, relativePoint: CGPoint(x: dx, y: dy))
        if let cur = virtualCursor {
            virtualCursor = CGPoint(x: cur.x + CGFloat(dx), y: cur.y + CGFloat(dy))
        }
    }

    func sendMouseButton(button: Int, down: Bool) {
        guard let input = spiceInput else { return }
        let csButton: CSInputButton = (button == 1) ? .right : .left
        if down {
            currentButtonMask.insert(csButton)
        } else {
            currentButtonMask.remove(csButton)
        }
        input.sendMouseButton(csButton, mask: currentButtonMask, pressed: down)
    }

    // MARK: - Touch → absolute pointer

    /// Approximate guest cursor position for the relative-mouse fallback
    /// (used when the SPICE server refuses absolute / client mouse mode).
    private var virtualCursor: CGPoint?

    private func guestDisplaySize() -> CGSize {
        primaryDisplay?.displaySize ?? CGSize(width: 1024, height: 768)
    }

    private func sendPointer(to target: CGPoint) {
        guard let input = spiceInput else { return }
        if input.serverModeCursor {
            // Still in relative (server) mode: emit a relative delta from a
            // virtual cursor that starts at the middle of the display.
            let gs = guestDisplaySize()
            let cur = virtualCursor ?? CGPoint(x: gs.width / 2, y: gs.height / 2)
            let delta = CGPoint(x: target.x - cur.x, y: target.y - cur.y)
            if abs(delta.x) > 0.01 || abs(delta.y) > 0.01 {
                input.sendMouseMotion(currentButtonMask, relativePoint: delta)
            }
            virtualCursor = target
            return
        }
        input.sendMousePosition(currentButtonMask, absolutePoint: target)
    }

    func sendTouchDown(at point: CGPoint) {
        guard let input = spiceInput else { return }
        if input.serverModeCursor {
            input.requestMouseMode(false) // ask for absolute mode; may be refused
        }
        currentButtonMask.insert(.left)
        sendPointer(to: point)
        input.sendMouseButton(.left, mask: currentButtonMask, pressed: true)
    }

    func sendTouchMove(to point: CGPoint) {
        sendPointer(to: point)
    }

    func sendTouchUp(at point: CGPoint) {
        guard let input = spiceInput else { return }
        sendPointer(to: point)
        currentButtonMask.remove(.left)
        input.sendMouseButton(.left, mask: currentButtonMask, pressed: false)
    }

    private func sendQMPCommand(_ payload: String) {
        guard let qmpURL = qmpSocketURL else { return }
        let conn = NWConnection(to: .unix(path: qmpURL.path), using: .tcp)
        conn.stateUpdateHandler = { state in
            if case .ready = state {
                conn.send(content: Data(payload.utf8), completion: .contentProcessed { _ in
                    conn.cancel()
                })
            }
        }
        conn.start(queue: DispatchQueue.global(qos: .utility))
    }

    private func cleanupSockets() {
        if let s = spiceSocketURL { try? FileManager.default.removeItem(at: s) }
        if let q = qmpSocketURL { try? FileManager.default.removeItem(at: q) }
    }

    private func appendLog(_ line: String) {
        statusLog.append(line)
        // Also goes to the unified log so `pymobiledevice3 syslog live` can read
        // on-device diagnostics (QEMU args, memory clamp, SPICE events).
        NSLog("[PocketWin] %@", line)
        onLogAppend?(line)
    }
}

extension CocoaSpiceQEMUBackend: CSConnectionDelegate {
    nonisolated func spiceConnected(_ connection: CSConnection) {
        Task { @MainActor in
            self.appendLog("[SPICE] Connected to guest display.")
            self.state = .running
        }
    }

    nonisolated func spiceDisconnected(_ connection: CSConnection) {
        Task { @MainActor in
            self.appendLog("[SPICE] Disconnected.")
        }
    }

    nonisolated func spiceInputAvailable(_ connection: CSConnection, input: CSInput) {
        Task { @MainActor in
            self.spiceInput = input
            input.requestMouseMode(false) // prefer touch-friendly absolute mode
            self.appendLog("[SPICE] Input channel ready.")
        }
    }

    nonisolated func spiceInputUnavailable(_ connection: CSConnection, input: CSInput) {
        Task { @MainActor in
            if self.spiceInput === input {
                self.spiceInput = nil
            }
        }
    }

    nonisolated func spiceError(_ connection: CSConnection, code: CSConnectionError, message: String?) {
        Task { @MainActor in
            self.appendLog("[SPICE] Error (\(code.rawValue)): \(message ?? "unknown")")
        }
    }

    nonisolated func spiceDisplayCreated(_ connection: CSConnection, display: CSDisplay) {
        Task { @MainActor in
            if display.isPrimaryDisplay || self.primaryDisplay == nil {
                self.primaryDisplay = display
                self.appendLog("[SPICE] Primary display attached (\(Int(display.displaySize.width))x\(Int(display.displaySize.height))).")
            }
        }
    }

    nonisolated func spiceDisplayUpdated(_ connection: CSConnection, display: CSDisplay) {
        Task { @MainActor in
            if display.isPrimaryDisplay || self.primaryDisplay == nil {
                self.primaryDisplay = display
            }
        }
    }

    nonisolated func spiceDisplayDestroyed(_ connection: CSConnection, display: CSDisplay) {
        Task { @MainActor in
            if self.primaryDisplay === display {
                self.primaryDisplay = nil
            }
        }
    }

    nonisolated func spiceAgentConnected(_ connection: CSConnection, supportingFeatures features: CSConnectionAgentFeature) {}
    nonisolated func spiceAgentDisconnected(_ connection: CSConnection) {}
    nonisolated func spiceForwardedPortOpened(_ connection: CSConnection, port: CSPort) {}
    nonisolated func spiceForwardedPortClosed(_ connection: CSConnection, port: CSPort) {}
}
#endif
