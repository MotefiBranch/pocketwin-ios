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

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .black
        mtkView.translatesAutoresizingMaskIntoConstraints = false
        mtkView.device = MTLCreateSystemDefaultDevice()
        mtkView.isPaused = false
        mtkView.enableSetNeedsDisplay = false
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

    func attach(display: CSDisplay?) {
        if boundDisplay === display { return }
        if let old = boundDisplay, let renderer {
            old.removeRenderer(renderer)
        }
        boundDisplay = display
        if let display, let renderer {
            display.addRenderer(renderer)
        }
    }

    deinit {
        if let display = boundDisplay, let renderer {
            display.removeRenderer(renderer)
        }
    }
}

struct SpiceMetalDisplayView: UIViewRepresentable {
    let display: CSDisplay?

    func makeUIView(context: Context) -> SpiceMetalViewContainer {
        let view = SpiceMetalViewContainer(frame: .zero)
        view.attach(display: display)
        return view
    }

    func updateUIView(_ uiView: SpiceMetalViewContainer, context: Context) {
        uiView.attach(display: display)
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
        AnyView(SpiceMetalDisplayView(display: primaryDisplay))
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

        let env: [String: String] = [
            "HOME": FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].path,
            "ANGLE_DEFAULT_PLATFORM": "metal"
        ]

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
