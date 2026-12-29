import SwiftUI
import UIKit

enum VirtualKeys {
    static let escape: UInt16 = 0x1B
    static let tab: UInt16 = 0x09
    static let enter: UInt16 = 0x0D
    static let space: UInt16 = 0x20
    static let backspace: UInt16 = 0x08
    static let shift: UInt16 = 0x10
    static let w: UInt16 = 0x57
    static let a: UInt16 = 0x41
    static let s: UInt16 = 0x53
    static let d: UInt16 = 0x44
    static let e: UInt16 = 0x45
    static let f: UInt16 = 0x46
    static let q: UInt16 = 0x51
    static let r: UInt16 = 0x52

    static func vk(for character: Character) -> UInt16? {
        let upper = String(character).uppercased()
        guard let scalar = upper.unicodeScalars.first, scalar.isASCII else { return nil }
        let value = scalar.value
        if value >= 65 && value <= 90 { return UInt16(value) }
        if value >= 48 && value <= 57 { return UInt16(value) }
        switch character {
        case " ": return space
        case "\n": return enter
        default: return nil
        }
    }
}

struct StreamView: View {
    @Environment(\.dismiss) private var dismiss
    let game: CatalogGame
    let endpoint: StreamEndpoint

    @StateObject private var stream = StreamSession()
    @State private var relativeLook = false
    @State private var lastCursor = CGPoint(x: 0.5, y: 0.5)
    @State private var keyboardText = ""
    @State private var lastTypedCount = 0
    @State private var showKeyboard = false
    @FocusState private var keyboardFocused: Bool
    @State private var hudVisible = true

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()

            if let image = stream.image {
                GeometryReader { proxy in
                    Image(uiImage: image)
                        .resizable()
                        .interpolation(.medium)
                        .aspectRatio(contentMode: .fit)
                        .frame(width: proxy.size.width, height: proxy.size.height)
                }
                .ignoresSafeArea()
            }

            TouchSurfaceView(
                relative: relativeLook,
                onAbsoluteMove: { x, y in
                    lastCursor = CGPoint(x: x, y: y)
                    stream.movePointer(x: Double(x), y: Double(y))
                },
                onAbsoluteButton: { x, y, button, down in
                    lastCursor = CGPoint(x: x, y: y)
                    stream.clickPointer(x: Double(x), y: Double(y), button: button, down: down)
                },
                onRelativeMove: { dx, dy in
                    stream.moveRelative(dx: dx, dy: dy)
                },
                onRelativeButton: { button, down in
                    stream.sendMouse(["relative": true, "dx": 0, "dy": 0, "button": button, "down": down])
                }
            )
            .ignoresSafeArea()
            .allowsHitTesting(stream.canSendInput)

            if !stream.canSendInput {
                statusOverlay
            }

            VStack(spacing: 0) {
                topBar
                Spacer()
                if stream.canSendInput {
                    if showKeyboard {
                        keyboardBar
                    }
                    bottomControls
                }
            }
        }
        .statusBarHidden()
        .persistentSystemOverlays(.hidden)
        .onAppear {
            stream.start(
                endpoint: endpoint,
                gameID: game.id,
                size: CGSize(width: 1280, height: 720),
                fps: 30,
                quality: 72
            )
        }
        .onDisappear {
            stream.disconnect()
        }
    }

    // MARK: - Overlays

    private var statusOverlay: some View {
        VStack(spacing: 18) {
            if case .failed(let message) = stream.state {
                Image(systemName: "wifi.exclamationmark")
                    .font(.system(size: 36, weight: .semibold))
                    .foregroundStyle(Color.pwAccent)
                Text("Stream unavailable")
                    .font(.title3.weight(.semibold))
                    .foregroundStyle(.white)
                Text(message)
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 32)
                HStack(spacing: 12) {
                    Button("Close") { dismiss() }
                        .buttonStyle(SecondaryButtonStyle())
                    Button("Try again") { stream.retry() }
                        .buttonStyle(PrimaryButtonStyle())
                }
            } else if case .stopped(let message) = stream.state {
                Text(message)
                    .font(.headline)
                    .foregroundStyle(.white)
                HStack(spacing: 12) {
                    Button("Close") { dismiss() }
                        .buttonStyle(SecondaryButtonStyle())
                    Button("Reconnect") { stream.retry() }
                        .buttonStyle(PrimaryButtonStyle())
                }
            } else {
                ProgressView()
                    .controlSize(.large)
                    .tint(Color.pwAccent)
                Text(game.subtitle)
                    .font(.headline)
                    .foregroundStyle(.white)
                Text(stream.statusLine)
                    .font(.subheadline)
                    .foregroundStyle(Color.pwMuted)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 32)
            }
        }
        .padding(24)
        .background(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .fill(Color.pwCard.opacity(0.92))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .stroke(Color.pwStroke, lineWidth: 1)
        )
        .padding(24)
    }

    private var topBar: some View {
        HStack(spacing: 8) {
            Button {
                stream.disconnect()
                dismiss()
            } label: {
                Image(systemName: "chevron.left")
                    .font(.body.weight(.bold))
                    .frame(width: 40, height: 36)
            }
            .accessibilityLabel("Back")

            VStack(alignment: .leading, spacing: 1) {
                Text(game.subtitle)
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                Text(streamSummary)
                    .font(.caption2)
                    .foregroundStyle(Color.pwMuted)
                    .lineLimit(1)
            }

            Spacer(minLength: 6)

            if stream.canSendInput {
                hudButton("keyboard", active: showKeyboard) {
                    showKeyboard.toggle()
                    if !showKeyboard { keyboardFocused = false }
                }
                hudButton("scope", active: relativeLook) {
                    // Switching modes releases held inputs so nothing sticks
                    // while the pointer changes from absolute to relative.
                    stream.releaseAllInputs()
                    relativeLook.toggle()
                }
                .accessibilityLabel(relativeLook ? "Mouse look mode on" : "Mouse look mode off")

                Button {
                    stream.releaseAllInputs()
                } label: {
                    Text("RELEASE")
                        .font(.caption2.weight(.bold))
                        .padding(.horizontal, 10)
                        .frame(height: 36)
                }
                .accessibilityLabel("Release all held keys and mouse buttons")

                Button {
                    stream.stopGame()
                    dismiss()
                } label: {
                    Image(systemName: "stop.fill")
                        .font(.caption.weight(.bold))
                        .foregroundStyle(.white)
                        .frame(width: 40, height: 36)
                        .background(Color.red.opacity(0.75), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
                .accessibilityLabel("Stop game on the PC")
            }
        }
        .foregroundStyle(.white)
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color.black.opacity(0.55))
        )
        .padding(.horizontal, 12)
        .padding(.top, 8)
    }

    private var streamSummary: String {
        switch stream.state {
        case .connecting: return "Connecting…"
        case .waiting: return stream.statusLine
        case .streaming:
            let info = stream.infoLine.isEmpty ? "" : " · \(stream.infoLine)"
            return "\(stream.fpsEstimate) fps\(info) · \(relativeLook ? "LOOK" : "POINTER")"
        case .failed: return "Stream error"
        case .stopped: return "Stopped"
        case .idle: return "Idle"
        }
    }

    private func hudButton(_ systemName: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.caption.weight(.bold))
                .frame(width: 40, height: 36)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(active ? Color.pwAccent.opacity(0.85) : Color.white.opacity(0.08))
                )
        }
    }

    private var keyboardBar: some View {
        HStack(spacing: 8) {
            TextField("Type on the PC…", text: $keyboardText)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .focused($keyboardFocused)
                .submitLabel(.send)
                .onSubmit { tapKey(VirtualKeys.enter) }
                .onChange(of: keyboardText) { newValue in
                    handleTypedText(newValue)
                }
                .padding(.horizontal, 12)
                .frame(height: 40)
                .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                .foregroundStyle(.white)

            quickKey("Esc", vk: VirtualKeys.escape)
            quickKey("Tab", vk: VirtualKeys.tab)
            quickKey("↵", vk: VirtualKeys.enter)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color.black.opacity(0.72))
    }

    private func quickKey(_ title: String, vk: UInt16) -> some View {
        Button {
            tapKey(vk)
        } label: {
            Text(title)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.white)
                .frame(minWidth: 44, minHeight: 40)
                .background(Color.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
    }

    private var bottomControls: some View {
        HStack(alignment: .bottom) {
            dpad
            Spacer(minLength: 8)
            mouseCluster
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 14)
    }

    private var dpad: some View {
        VStack(spacing: 6) {
            HoldButton(action: { key(VirtualKeys.w, $0) }) { keyLabel("W") }
            HStack(spacing: 6) {
                HoldButton(action: { key(VirtualKeys.a, $0) }) { keyLabel("A") }
                HoldButton(action: { key(VirtualKeys.s, $0) }) { keyLabel("S") }
                HoldButton(action: { key(VirtualKeys.d, $0) }) { keyLabel("D") }
            }
            HStack(spacing: 6) {
                HoldButton(action: { key(VirtualKeys.e, $0) }) { keyLabel("E") }
                HoldButton(action: { key(VirtualKeys.q, $0) }) { keyLabel("Q") }
                HoldButton(action: { key(VirtualKeys.r, $0) }) { keyLabel("R") }
            }
        }
    }

    private func keyLabel(_ text: String) -> some View {
        Text(text)
            .font(.footnote.weight(.bold))
            .foregroundStyle(.white)
            .frame(width: 48, height: 44)
    }

    private var mouseCluster: some View {
        VStack(alignment: .trailing, spacing: 8) {
            HStack(spacing: 8) {
                wheelButton("WHEEL ▲", delta: 120)
                wheelButton("WHEEL ▼", delta: -120)
            }
            HStack(spacing: 8) {
                HoldButton(action: { mouseButton(1, $0) }) {
                    Text("RIGHT")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 14)
                        .frame(height: 44)
                }
                HoldButton(action: { mouseButton(0, $0) }) {
                    Text("LEFT")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 18)
                        .frame(height: 44)
                }
            }
        }
    }

    private func wheelButton(_ title: String, delta: Int) -> some View {
        Button {
            stream.sendWheel(delta)
        } label: {
            Text(title)
                .font(.caption2.weight(.bold))
                .foregroundStyle(.white)
                .padding(.horizontal, 12)
                .frame(height: 40)
                .background(Color.black.opacity(0.55), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .stroke(Color.white.opacity(0.18), lineWidth: 1)
                )
        }
    }

    // MARK: - Input helpers

    private func key(_ vk: UInt16, _ down: Bool) {
        stream.sendKey(vk: vk, down: down)
    }

    private func tapKey(_ vk: UInt16) {
        stream.sendKey(vk: vk, down: true)
        stream.sendKey(vk: vk, down: false)
    }

    private func mouseButton(_ button: Int, _ down: Bool) {
        if relativeLook {
            stream.sendMouse(["relative": true, "dx": 0, "dy": 0, "button": button, "down": down])
        } else {
            stream.clickPointer(x: Double(lastCursor.x), y: Double(lastCursor.y), button: button, down: down)
        }
    }

    private func handleTypedText(_ value: String) {
        if value.count < lastTypedCount {
            tapKey(VirtualKeys.backspace)
        } else if value.count > lastTypedCount, let added = value.last {
            tapKey(VirtualKeys.space == 0x20 && added == " " ? VirtualKeys.space : (VirtualKeys.vk(for: added) ?? 0))
        }
        lastTypedCount = value.count
        if value.count >= 32 {
            keyboardText = ""
            lastTypedCount = 0
        }
    }
}

// MARK: - Touch surface

struct TouchSurfaceView: UIViewRepresentable {
    var relative: Bool
    var onAbsoluteMove: (CGFloat, CGFloat) -> Void
    var onAbsoluteButton: (CGFloat, CGFloat, Int, Bool) -> Void
    var onRelativeMove: (Int, Int) -> Void
    var onRelativeButton: (Int, Bool) -> Void

    func makeUIView(context: Context) -> TouchSurfaceUIView {
        let view = TouchSurfaceUIView()
        view.isMultipleTouchEnabled = true
        view.backgroundColor = .clear
        return view
    }

    func updateUIView(_ uiView: TouchSurfaceUIView, context: Context) {
        uiView.relative = relative
        uiView.onAbsoluteMove = onAbsoluteMove
        uiView.onAbsoluteButton = onAbsoluteButton
        uiView.onRelativeMove = onRelativeMove
        uiView.onRelativeButton = onRelativeButton
    }
}

final class TouchSurfaceUIView: UIView {
    var relative = false
    var onAbsoluteMove: ((CGFloat, CGFloat) -> Void)?
    var onAbsoluteButton: ((CGFloat, CGFloat, Int, Bool) -> Void)?
    var onRelativeMove: ((Int, Int) -> Void)?
    var onRelativeButton: ((Int, Bool) -> Void)?

    private weak var primaryTouch: UITouch?
    private var lastPoint = CGPoint.zero
    private var accumX: CGFloat = 0
    private var accumY: CGFloat = 0
    private var totalMove: CGFloat = 0
    private var primaryDown = false
    private var lastNormalized = CGPoint(x: 0.5, y: 0.5)

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard primaryTouch == nil, let touch = touches.first else { return }
        primaryTouch = touch
        lastPoint = touch.location(in: self)
        accumX = 0
        accumY = 0
        totalMove = 0
        if relative {
            primaryDown = false
        } else {
            let point = normalized(lastPoint)
            lastNormalized = point
            onAbsoluteMove?(point.x, point.y)
            onAbsoluteButton?(point.x, point.y, 0, true)
            primaryDown = true
        }
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let touch = primaryTouch, touches.contains(touch) else { return }
        let point = touch.location(in: self)
        if relative {
            let delta = CGPoint(x: point.x - lastPoint.x, y: point.y - lastPoint.y)
            lastPoint = point
            totalMove += abs(delta.x) + abs(delta.y)
            accumX += delta.x * 1.6
            accumY += delta.y * 1.6
            let dx = Int(accumX.rounded(.towardZero))
            let dy = Int(accumY.rounded(.towardZero))
            if dx != 0 || dy != 0 {
                accumX -= CGFloat(dx)
                accumY -= CGFloat(dy)
                onRelativeMove?(dx, dy)
            }
        } else {
            let normalizedPoint = normalized(point)
            lastNormalized = normalizedPoint
            lastPoint = point
            onAbsoluteMove?(normalizedPoint.x, normalizedPoint.y)
        }
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let touch = primaryTouch, touches.contains(touch) else { return }
        finish(touch)
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let touch = primaryTouch, touches.contains(touch) else { return }
        finish(touch)
    }

    private func finish(_ touch: UITouch) {
        if relative {
            // A short tap without movement is a left click at the current
            // pointer position; dragging rotates the game camera.
            if totalMove < 12 {
                onRelativeButton?(0, true)
                onRelativeButton?(0, false)
            }
        } else if primaryDown {
            onAbsoluteButton?(lastNormalized.x, lastNormalized.y, 0, false)
        }
        primaryDown = false
        primaryTouch = nil
    }

    private func normalized(_ point: CGPoint) -> CGPoint {
        guard bounds.width > 0, bounds.height > 0 else { return CGPoint(x: 0.5, y: 0.5) }
        return CGPoint(
            x: min(1, max(0, point.x / bounds.width)),
            y: min(1, max(0, point.y / bounds.height))
        )
    }
}

// MARK: - Hold button

struct HoldButton<Content: View>: View {
    let action: (Bool) -> Void
    let content: Content
    @State private var active = false

    init(action: @escaping (Bool) -> Void, @ViewBuilder content: () -> Content) {
        self.action = action
        self.content = content()
    }

    var body: some View {
        content
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(active ? Color.pwAccent.opacity(0.85) : Color.black.opacity(0.55))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(Color.white.opacity(0.18), lineWidth: 1)
            )
            .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { _ in
                        if !active {
                            active = true
                            action(true)
                        }
                    }
                    .onEnded { _ in
                        if active {
                            active = false
                            action(false)
                        }
                    }
            )
            .onDisappear {
                if active {
                    active = false
                    action(false)
                }
            }
    }
}
