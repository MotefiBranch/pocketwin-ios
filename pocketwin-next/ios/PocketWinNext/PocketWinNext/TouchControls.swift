import SwiftUI
import UIKit

private let widgetCorner: CGFloat = 14

private func widgetBackground(selected: Bool = false, active: Bool = false) -> some View {
    RoundedRectangle(cornerRadius: widgetCorner, style: .continuous)
        .fill(
            active
                ? Color.pwAccent.opacity(0.65)
                : Color.black.opacity(0.42)
        )
        .overlay(
            RoundedRectangle(cornerRadius: widgetCorner, style: .continuous)
                .stroke(
                    selected ? Color.white.opacity(0.9) : Color.white.opacity(0.28),
                    style: StrokeStyle(lineWidth: selected ? 2 : 1, dash: selected ? [6, 4] : [])
                )
        )
}

struct TouchControlsLayer: View {
    let profile: TouchProfile
    let input: TouchInputActions

    var body: some View {
        GeometryReader { proxy in
            let size = proxy.size
            ZStack(alignment: .topLeading) {
                ForEach(profile.widgets) { widget in
                    TouchWidgetHost(widget: widget, input: input)
                        .frame(
                            width: max(24, CGFloat(widget.width) * size.width),
                            height: max(24, CGFloat(widget.height) * size.height)
                        )
                        .opacity(widget.opacity)
                        .position(
                            x: CGFloat(widget.x + widget.width / 2) * size.width,
                            y: CGFloat(widget.y + widget.height / 2) * size.height
                        )
                }
            }
            .frame(width: size.width, height: size.height, alignment: .topLeading)
        }
        .ignoresSafeArea()
    }
}

struct TouchWidgetHost: View {
    let widget: TouchWidget
    let input: TouchInputActions

    var body: some View {
        switch widget.kind {
        case .key:
            if let vk = widget.keys.first {
                HoldButton(action: { down in
                    if down { input.keyDown(vk) } else { input.keyUp(vk) }
                }) {
                    Text(widget.label)
                        .font(.system(size: 15, weight: .bold, design: .rounded))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                        .minimumScaleFactor(0.5)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .padding(4)
                }
            } else {
                emptyWidget
            }
        case .chord:
            let keys = widget.effectiveKeys
            HoldButton(action: { down in
                if down {
                    keys.forEach { input.keyDown($0) }
                } else {
                    keys.reversed().forEach { input.keyUp($0) }
                }
            }) {
                Text(widget.label)
                    .font(.system(size: 13, weight: .bold, design: .rounded))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                    .minimumScaleFactor(0.5)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .padding(4)
            }
        case .mouseButton:
            let button = widget.effectiveButton
            HoldButton(action: { down in
                if down { input.mouseDown(button) } else { input.mouseUp(button) }
            }) {
                Text(widget.label)
                    .font(.system(size: 13, weight: .bold, design: .rounded))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                    .minimumScaleFactor(0.5)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .padding(4)
            }
        case .wheel:
            let delta = widget.effectiveWheelDelta
            Button {
                input.wheel(delta)
            } label: {
                Text(widget.label)
                    .font(.system(size: 13, weight: .bold, design: .rounded))
                    .foregroundStyle(.white)
                    .lineLimit(1)
                    .minimumScaleFactor(0.5)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .padding(4)
                    .background(widgetBackground())
            }
            .buttonStyle(.plain)
        case .dpad, .joystick:
            DirectionalControlHost(widget: widget, input: input)
        case .trackpad:
            TrackpadHost(input: input, label: widget.label)
        }
    }

    private var emptyWidget: some View {
        RoundedRectangle(cornerRadius: widgetCorner, style: .continuous)
            .fill(Color.black.opacity(0.25))
    }
}

private struct DirectionalControlHost: View {
    let widget: TouchWidget
    let input: TouchInputActions

    @State private var activeDirections: Set<Int> = []
    @State private var stickVector: CGPoint = .zero

    var body: some View {
        let keys = widget.effectiveKeys
        let isStick = widget.kind == .joystick
        GeometryReader { proxy in
            ZStack {
                DirectionalControlView(
                    keys: keys,
                    style: isStick ? .joystick : .dpad,
                    onKeyDown: input.keyDown,
                    onKeyUp: input.keyUp,
                    onActiveChange: { next in
                        if activeDirections != next {
                            activeDirections = next
                        }
                    },
                    onVectorChange: { vector in
                        if isStick, stickVector != vector {
                            stickVector = vector
                        }
                    }
                )
                Group {
                    if isStick {
                        joystickVisual(in: proxy.size)
                    } else {
                        dpadVisual(in: proxy.size)
                    }
                }
                .allowsHitTesting(false)
            }
        }
        .background(widgetBackground())
        .clipShape(RoundedRectangle(cornerRadius: widgetCorner, style: .continuous))
    }

    private func dpadVisual(in size: CGSize) -> some View {
        let cellWidth = max(1, size.width / 3)
        let cellHeight = max(1, size.height / 3)
        return ZStack(alignment: .topLeading) {
            arrowCell(0, symbol: "arrowtriangle.up.fill")
                .frame(width: cellWidth, height: cellHeight)
                .position(x: size.width / 2, y: cellHeight / 2)
            arrowCell(1, symbol: "arrowtriangle.left.fill")
                .frame(width: cellWidth, height: cellHeight)
                .position(x: cellWidth / 2, y: size.height / 2)
            arrowCell(2, symbol: "arrowtriangle.down.fill")
                .frame(width: cellWidth, height: cellHeight)
                .position(x: size.width / 2, y: size.height - cellHeight / 2)
            arrowCell(3, symbol: "arrowtriangle.right.fill")
                .frame(width: cellWidth, height: cellHeight)
                .position(x: size.width - cellWidth / 2, y: size.height / 2)
        }
        .frame(width: size.width, height: size.height, alignment: .topLeading)
    }

    private func arrowCell(_ index: Int, symbol: String) -> some View {
        let active = activeDirections.contains(index)
        return Image(systemName: symbol)
            .font(.system(size: 14, weight: .bold))
            .foregroundStyle(active ? Color.white : Color.white.opacity(0.8))
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(active ? Color.pwAccent.opacity(0.75) : Color.clear)
                    .padding(2)
            )
    }

    private func joystickVisual(in size: CGSize) -> some View {
        let radius = max(1, min(size.width, size.height) / 2 - 5)
        let knobRadius = max(10, radius * 0.42)
        let travel = max(0, radius - knobRadius)
        let vectorLength = sqrt(stickVector.x * stickVector.x + stickVector.y * stickVector.y)
        let clampedVector: CGPoint = vectorLength > 1
            ? CGPoint(x: stickVector.x / vectorLength, y: stickVector.y / vectorLength)
            : stickVector
        return ZStack {
            Circle()
                .fill(Color.black.opacity(0.22))
                .frame(width: radius * 2, height: radius * 2)
            Circle()
                .stroke(Color.white.opacity(0.3), lineWidth: 1.5)
                .frame(width: radius * 2, height: radius * 2)
            Image(systemName: "plus")
                .font(.system(size: max(10, radius * 0.45), weight: .regular))
                .foregroundStyle(Color.white.opacity(0.22))
            Circle()
                .fill(activeDirections.isEmpty ? Color.white.opacity(0.5) : Color.pwAccent.opacity(0.9))
                .frame(width: knobRadius * 2, height: knobRadius * 2)
                .overlay(Circle().stroke(Color.white.opacity(0.7), lineWidth: 1))
                .offset(
                    x: clampedVector.x * travel,
                    y: clampedVector.y * travel
                )
        }
        .frame(width: size.width, height: size.height)
    }
}

private struct DirectionalControlView: UIViewRepresentable {
    let keys: [UInt16]
    let style: DirectionalControlUIView.Style
    let onKeyDown: (UInt16) -> Void
    let onKeyUp: (UInt16) -> Void
    let onActiveChange: (Set<Int>) -> Void
    let onVectorChange: (CGPoint) -> Void

    func makeUIView(context: Context) -> DirectionalControlUIView {
        let view = DirectionalControlUIView()
        view.backgroundColor = .clear
        view.isMultipleTouchEnabled = true
        return view
    }

    func updateUIView(_ view: DirectionalControlUIView, context: Context) {
        view.configure(
            keys: keys,
            style: style,
            onKeyDown: onKeyDown,
            onKeyUp: onKeyUp,
            onActiveChange: onActiveChange,
            onVectorChange: onVectorChange
        )
    }
}

final class DirectionalControlUIView: UIView {
    enum Style: Equatable {
        case dpad
        case joystick
    }

    var keys: [UInt16] = []
    var style: Style = .dpad
    var onKeyDown: ((UInt16) -> Void)?
    var onKeyUp: ((UInt16) -> Void)?
    var onActiveChange: ((Set<Int>) -> Void)?
    var onVectorChange: ((CGPoint) -> Void)?

    private weak var activeTouch: UITouch?
    private var directions: Set<Int> = []
    private var displayedVector: CGPoint = .zero

    override init(frame: CGRect) {
        super.init(frame: frame)
        isMultipleTouchEnabled = true
        backgroundColor = .clear
    }

    required init?(coder: NSCoder) {
        super.init(coder: coder)
        isMultipleTouchEnabled = true
        backgroundColor = .clear
    }

    func configure(
        keys: [UInt16],
        style: Style,
        onKeyDown: @escaping (UInt16) -> Void,
        onKeyUp: @escaping (UInt16) -> Void,
        onActiveChange: @escaping (Set<Int>) -> Void,
        onVectorChange: @escaping (CGPoint) -> Void
    ) {
        if self.keys != keys || self.style != style {
            releaseAll()
            clearVector()
            self.keys = keys
            self.style = style
        }
        self.onKeyDown = onKeyDown
        self.onKeyUp = onKeyUp
        self.onActiveChange = onActiveChange
        self.onVectorChange = onVectorChange
    }

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard activeTouch == nil, let touch = touches.first else { return }
        activeTouch = touch
        update(at: touch.location(in: self))
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let activeTouch, touches.contains(activeTouch) else { return }
        update(at: activeTouch.location(in: self))
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let activeTouch, touches.contains(activeTouch) else { return }
        self.activeTouch = nil
        releaseAll()
        clearVector()
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let activeTouch, touches.contains(activeTouch) else { return }
        self.activeTouch = nil
        releaseAll()
        clearVector()
    }

    override func didMoveToWindow() {
        super.didMoveToWindow()
        if window == nil {
            activeTouch = nil
            releaseAll()
            clearVector()
        }
    }

    /// Maps the finger's position anywhere inside the control to up/left/down/right
    /// keys. Movement is tracked across the whole widget so a finger can slide
    /// from W to A to S to D without lifting.
    static func directions(for point: CGPoint, bounds: CGRect, deadzone: Double) -> Set<Int> {
        guard bounds.width > 0, bounds.height > 0 else { return [] }
        let rawX = Double((point.x - bounds.midX) / (bounds.width / 2))
        let rawY = Double((point.y - bounds.midY) / (bounds.height / 2))
        let nx = max(-1, min(1, rawX))
        let ny = max(-1, min(1, rawY))
        let magnitude = (nx * nx + ny * ny).squareRoot()
        guard magnitude >= deadzone else { return [] }
        let ax = abs(nx)
        let ay = abs(ny)
        var next = Set<Int>()
        if ay >= 0.25 && ay >= ax * 0.45 {
            next.insert(ny < 0 ? 0 : 2)
        }
        if ax >= 0.25 && ax >= ay * 0.45 {
            next.insert(nx < 0 ? 1 : 3)
        }
        return next
    }

    private func update(at point: CGPoint) {
        let halfWidth = max(1, bounds.width / 2)
        let halfHeight = max(1, bounds.height / 2)
        let nx = max(-1, min(1, Double((point.x - bounds.midX) / halfWidth)))
        let ny = max(-1, min(1, Double((point.y - bounds.midY) / halfHeight)))
        let deadzone = style == .joystick ? 0.22 : 0.12
        apply(Self.directions(for: point, bounds: bounds, deadzone: deadzone))

        if style == .joystick {
            var vector = CGPoint(x: nx, y: ny)
            let length = sqrt(vector.x * vector.x + vector.y * vector.y)
            if length > 1 {
                vector = CGPoint(x: vector.x / length, y: vector.y / length)
            }
            if abs(vector.x - displayedVector.x) > 0.01 || abs(vector.y - displayedVector.y) > 0.01 {
                displayedVector = vector
                onVectorChange?(vector)
            }
        }
    }

    private func apply(_ next: Set<Int>) {
        guard next != directions else { return }
        let released = directions.subtracting(next).sorted()
        let pressed = next.subtracting(directions).sorted()
        directions = next
        for index in released where index < keys.count {
            onKeyUp?(keys[index])
        }
        for index in pressed where index < keys.count {
            onKeyDown?(keys[index])
        }
        onActiveChange?(next)
    }

    private func releaseAll() {
        apply([])
    }

    private func clearVector() {
        guard displayedVector != .zero else { return }
        displayedVector = .zero
        onVectorChange?(.zero)
    }
}

private struct TrackpadHost: View {
    let input: TouchInputActions
    let label: String

    var body: some View {
        ZStack {
            TrackpadTouchView(input: input)
            VStack(spacing: 2) {
                Image(systemName: "hand.draw.fill")
                    .font(.system(size: 14, weight: .semibold))
                Text(label)
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .lineLimit(1)
            }
            .foregroundStyle(.white.opacity(0.55))
            .allowsHitTesting(false)
        }
        .background(
            RoundedRectangle(cornerRadius: widgetCorner, style: .continuous)
                .fill(Color.black.opacity(0.35))
        )
        .overlay(
            RoundedRectangle(cornerRadius: widgetCorner, style: .continuous)
                .stroke(Color.white.opacity(0.28), lineWidth: 1)
        )
        .clipShape(RoundedRectangle(cornerRadius: widgetCorner, style: .continuous))
    }
}

private struct TrackpadTouchView: UIViewRepresentable {
    let input: TouchInputActions

    func makeUIView(context: Context) -> TrackpadUIView {
        let view = TrackpadUIView()
        view.backgroundColor = .clear
        view.isMultipleTouchEnabled = true
        return view
    }

    func updateUIView(_ view: TrackpadUIView, context: Context) {
        view.onRelativeMove = input.relativeMove
        view.onClick = input.click
    }
}

final class TrackpadUIView: UIView {
    var onRelativeMove: ((Int, Int) -> Void)?
    var onClick: ((Int) -> Void)?

    private weak var primaryTouch: UITouch?
    private var activeTouches = Set<UITouch>()
    private var lastPoint: CGPoint = .zero
    private var accumX: CGFloat = 0
    private var accumY: CGFloat = 0
    private var totalMove: CGFloat = 0
    private var maxTouches = 1

    override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent?) {
        activeTouches.formUnion(touches)
        if primaryTouch == nil, let touch = touches.first {
            primaryTouch = touch
            lastPoint = touch.location(in: self)
            accumX = 0
            accumY = 0
            totalMove = 0
            maxTouches = 1
        }
        maxTouches = max(maxTouches, activeTouches.count)
    }

    override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let primaryTouch, touches.contains(primaryTouch) else { return }
        let point = primaryTouch.location(in: self)
        let dx = point.x - lastPoint.x
        let dy = point.y - lastPoint.y
        lastPoint = point
        totalMove += abs(dx) + abs(dy)
        // Only a single finger on this trackpad drives relative movement;
        // fingers resting on other widgets must not turn a look drag into a
        // tap, and two fingers on the trackpad are reserved for a right click.
        guard activeTouches.count == 1, maxTouches == 1 else { return }
        accumX += dx * 1.7
        accumY += dy * 1.7
        let stepX = Int(accumX)
        let stepY = Int(accumY)
        if stepX != 0 || stepY != 0 {
            accumX -= CGFloat(stepX)
            accumY -= CGFloat(stepY)
            onRelativeMove?(stepX, stepY)
        }
    }

    override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent?) {
        guard let primaryTouch else {
            activeTouches.subtract(touches)
            resetIfIdle()
            return
        }
        activeTouches.subtract(touches)
        if touches.contains(primaryTouch) {
            if totalMove < 12 {
                onClick?(maxTouches >= 2 ? 1 : 0)
            }
            self.primaryTouch = nil
        }
        resetIfIdle()
    }

    override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent?) {
        activeTouches.subtract(touches)
        if let primaryTouch, touches.contains(primaryTouch) {
            self.primaryTouch = nil
        }
        resetIfIdle()
    }

    private func resetIfIdle() {
        guard activeTouches.isEmpty else { return }
        primaryTouch = nil
        maxTouches = 1
        totalMove = 0
        accumX = 0
        accumY = 0
    }
}

// MARK: - Inspector

struct WidgetInspector: View {
    @ObservedObject var editor: TouchProfileEditor
    let id: UUID
    let onDelete: () -> Void

    @State private var fieldText: String = ""

    var body: some View {
        if let widget = editor.widget(id: id) {
            VStack(spacing: 9) {
                HStack(spacing: 8) {
                    Image(systemName: widget.kind.systemImage)
                        .font(.footnote.weight(.bold))
                        .foregroundStyle(Color.pwAccent)
                    Text(widget.kind.title.uppercased())
                        .font(.caption.weight(.bold))
                        .foregroundStyle(Color.pwMuted)
                    Spacer()
                    Button(role: .destructive, action: onDelete) {
                        Label("Delete", systemImage: "trash")
                            .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.red.opacity(0.9))
                }

                HStack(spacing: 8) {
                    Text("Label")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Color.pwMuted)
                        .frame(width: 46, alignment: .leading)
                    TextField("Label", text: Binding(
                        get: { editor.widget(id: id)?.label ?? "" },
                        set: { value in
                            editor.liveUpdateWidget(id: id) { $0.label = value }
                        }
                    ))
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .font(.footnote.weight(.semibold))
                    .padding(.horizontal, 9)
                    .frame(height: 34)
                    .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }

                configRow(for: widget)

                if widget.kind != .trackpad {
                    HStack(spacing: 8) {
                        Text("Opacity")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(Color.pwMuted)
                            .frame(width: 64, alignment: .leading)
                        Slider(
                            value: Binding(
                                get: { editor.widget(id: id)?.opacity ?? 0.7 },
                                set: { value in
                                    editor.liveUpdateWidget(id: id) { $0.opacity = value }
                                }
                            ),
                            in: 0.15...1.0,
                            onEditingChanged: { editing in
                                if editing {
                                    editor.pushUndo()
                                }
                            }
                        )
                        .tint(Color.pwAccent)
                        Text("\(Int(((editor.widget(id: id)?.opacity ?? 0.7) * 100).rounded()))%")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(Color.pwMuted)
                            .frame(width: 38, alignment: .trailing)
                    }
                }
            }
            .onAppear { syncFields(widget) }
            .onChange(of: id) { _ in
                if let current = editor.widget(id: id) {
                    syncFields(current)
                }
            }
        }
    }

    @ViewBuilder
    private func configRow(for widget: TouchWidget) -> some View {
        switch widget.kind {
        case .key, .chord:
            keysEditor(for: widget.kind)
        case .dpad, .joystick:
            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    Text("Style")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(Color.pwMuted)
                        .frame(width: 46, alignment: .leading)
                    pickerButton("D-pad", selected: widget.kind == .dpad) {
                        editor.updateWidget(id: id) { $0.kind = .dpad }
                    }
                    pickerButton("Joystick", selected: widget.kind == .joystick) {
                        editor.updateWidget(id: id) { $0.kind = .joystick }
                    }
                }
                keysEditor(for: widget.kind)
            }
        case .mouseButton:
            HStack(spacing: 8) {
                Text("Button")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwMuted)
                    .frame(width: 46, alignment: .leading)
                pickerButton("Left", selected: widget.effectiveButton == 0) {
                    editor.updateWidget(id: id) { $0.button = 0 }
                }
                pickerButton("Right", selected: widget.effectiveButton == 1) {
                    editor.updateWidget(id: id) { $0.button = 1 }
                }
            }
        case .wheel:
            HStack(spacing: 8) {
                Text("Scroll")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwMuted)
                    .frame(width: 46, alignment: .leading)
                pickerButton("Up", selected: widget.effectiveWheelDelta > 0) {
                    editor.updateWidget(id: id) { $0.wheelDelta = 120 }
                }
                pickerButton("Down", selected: widget.effectiveWheelDelta < 0) {
                    editor.updateWidget(id: id) { $0.wheelDelta = -120 }
                }
            }
        case .trackpad:
            Text("One-finger drag moves the mouse; a quick tap clicks.")
                .font(.caption)
                .foregroundStyle(Color.pwMuted)
                .multilineTextAlignment(.center)
        }
    }

    private func keysEditor(for kind: TouchWidgetKind) -> some View {
        HStack(spacing: 8) {
            Text(fieldTitle(kind))
                .font(.caption.weight(.semibold))
                .foregroundStyle(Color.pwMuted)
                .frame(width: 46, alignment: .leading)
            TextField(fieldPlaceholder(kind), text: $fieldText)
                .textInputAutocapitalization(.characters)
                .autocorrectionDisabled()
                .font(.footnote.weight(.semibold))
                .padding(.horizontal, 9)
                .frame(height: 34)
                .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                .onSubmit { applyFieldText() }
            Button("Apply") {
                applyFieldText()
            }
            .font(.caption.weight(.bold))
            .buttonStyle(.plain)
            .padding(.horizontal, 10)
            .frame(height: 34)
            .background(Color.pwAccent.opacity(0.85), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        }
    }

    private func pickerButton(_ title: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.caption.weight(.bold))
                .foregroundStyle(.white)
                .padding(.horizontal, 14)
                .frame(height: 34)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(selected ? Color.pwAccent.opacity(0.85) : Color.white.opacity(0.10))
                )
        }
        .buttonStyle(.plain)
    }

    private func fieldTitle(_ kind: TouchWidgetKind) -> String {
        switch kind {
        case .key: return "Key"
        case .chord: return "Chord"
        case .dpad, .joystick: return "Keys"
        default: return ""
        }
    }

    private func fieldPlaceholder(_ kind: TouchWidgetKind) -> String {
        switch kind {
        case .key: return "E, Space, Shift"
        case .chord: return "Shift+W, Ctrl+Enter"
        case .dpad, .joystick: return "W, A, S, D"
        default: return ""
        }
    }

    private func syncFields(_ widget: TouchWidget) {
        fieldText = VirtualKeys.displayList(widget.effectiveKeys)
    }

    private func applyFieldText() {
        guard let widget = editor.widget(id: id) else { return }
        let trimmed = fieldText.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return }
        switch widget.kind {
        case .key:
            guard let vk = VirtualKeys.vk(named: trimmed) else { return }
            editor.updateWidget(id: id) { item in
                item.keys = [vk]
            }
        case .chord:
            guard let keys = VirtualKeys.parseKeyList(trimmed), keys.count >= 2 else { return }
            editor.updateWidget(id: id) { item in
                item.keys = keys
            }
        case .dpad, .joystick:
            guard let keys = VirtualKeys.parseKeyList(trimmed), keys.count == 4 else { return }
            editor.updateWidget(id: id) { item in
                item.keys = keys
            }
        default:
            break
        }
        if let updated = editor.widget(id: id) {
            syncFields(updated)
        }
    }
}

// MARK: - Editor layer

struct TouchEditorLayer: View {
    @ObservedObject var editor: TouchProfileEditor
    @Binding var selectedID: UUID?

    var body: some View {
        GeometryReader { proxy in
            let size = proxy.size
            ZStack(alignment: .topLeading) {
                Color.black.opacity(0.16)
                    .contentShape(Rectangle())
                    .onTapGesture { selectedID = nil }
                ForEach(editor.profile.widgets) { widget in
                    EditableWidgetView(
                        widget: widget,
                        container: size,
                        selected: selectedID == widget.id,
                        onSelect: { selectedID = widget.id },
                        onBeginChange: { editor.pushUndo() },
                        onChange: { updated in
                            editor.liveUpdateWidget(id: updated.id) { $0 = updated }
                        }
                    )
                    .frame(
                        width: max(24, CGFloat(widget.width) * size.width),
                        height: max(24, CGFloat(widget.height) * size.height)
                    )
                    .position(
                        x: CGFloat(widget.x + widget.width / 2) * size.width,
                        y: CGFloat(widget.y + widget.height / 2) * size.height
                    )
                }
            }
            .frame(width: size.width, height: size.height, alignment: .topLeading)
        }
        .ignoresSafeArea()
    }
}

struct EditableWidgetView: View {
    let widget: TouchWidget
    let container: CGSize
    let selected: Bool
    let onSelect: () -> Void
    let onBeginChange: () -> Void
    let onChange: (TouchWidget) -> Void

    @State private var dragStart: CGPoint?
    @State private var resizeStart: CGSize?

    var body: some View {
        ZStack(alignment: .topLeading) {
            VStack(spacing: 3) {
                Image(systemName: widget.kind.systemImage)
                    .font(.system(size: 14, weight: .semibold))
                Text(widget.label)
                    .font(.system(size: 11, weight: .bold, design: .rounded))
                    .lineLimit(1)
                    .minimumScaleFactor(0.5)
            }
            .foregroundStyle(.white.opacity(0.9))
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(4)

            if selected {
                Image(systemName: "arrow.up.left.and.arrow.down.right")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(.white)
                    .frame(width: 26, height: 26)
                    .background(Circle().fill(Color.pwAccent))
                    .overlay(Circle().stroke(Color.white.opacity(0.85), lineWidth: 1))
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomTrailing)
                    .offset(x: 10, y: 10)
                    .gesture(resizeGesture)
            }
        }
        .background(widgetBackground(selected: selected))
        .contentShape(Rectangle())
        .gesture(moveGesture)
        .onTapGesture { onSelect() }
    }

    private var moveGesture: some Gesture {
        DragGesture(minimumDistance: 3)
            .onChanged { value in
                if dragStart == nil {
                    dragStart = CGPoint(x: widget.x, y: widget.y)
                    onSelect()
                    onBeginChange()
                }
                guard let start = dragStart, container.width > 0, container.height > 0 else { return }
                let newX = Double(start.x) + Double(value.translation.width / container.width)
                let newY = Double(start.y) + Double(value.translation.height / container.height)
                onChange(widget.moved(toX: newX, y: newY))
            }
            .onEnded { _ in
                dragStart = nil
            }
    }

    private var resizeGesture: some Gesture {
        DragGesture(minimumDistance: 1)
            .onChanged { value in
                if resizeStart == nil {
                    resizeStart = CGSize(width: widget.width, height: widget.height)
                    onSelect()
                    onBeginChange()
                }
                guard let start = resizeStart, container.width > 0, container.height > 0 else { return }
                let newWidth = Double(start.width) + Double(value.translation.width / container.width)
                let newHeight = Double(start.height) + Double(value.translation.height / container.height)
                onChange(widget.resized(toWidth: newWidth, height: newHeight))
            }
            .onEnded { _ in
                resizeStart = nil
            }
    }
}
