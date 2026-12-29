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
        case .dpad:
            DPadHost(widget: widget, input: input)
        case .trackpad:
            TrackpadHost(input: input, label: widget.label)
        }
    }

    private var emptyWidget: some View {
        RoundedRectangle(cornerRadius: widgetCorner, style: .continuous)
            .fill(Color.black.opacity(0.25))
    }
}

private struct DPadHost: View {
    let widget: TouchWidget
    let input: TouchInputActions

    var body: some View {
        let keys = widget.effectiveKeys
        GeometryReader { proxy in
            let gap: CGFloat = 4
            let buttonWidth = max(16, (proxy.size.width - gap * 2) / 3)
            let buttonHeight = max(16, (proxy.size.height - gap) / 2)
            ZStack(alignment: .topLeading) {
                dpadKey(keys[0], symbol: "arrowtriangle.up.fill")
                    .frame(width: buttonWidth, height: buttonHeight)
                    .position(x: buttonWidth + gap + buttonWidth / 2, y: buttonHeight / 2)
                dpadKey(keys[1], symbol: "arrowtriangle.left.fill")
                    .frame(width: buttonWidth, height: buttonHeight)
                    .position(x: buttonWidth / 2, y: buttonHeight + gap + buttonHeight / 2)
                dpadKey(keys[2], symbol: "arrowtriangle.down.fill")
                    .frame(width: buttonWidth, height: buttonHeight)
                    .position(x: buttonWidth + gap + buttonWidth / 2, y: buttonHeight + gap + buttonHeight / 2)
                dpadKey(keys[3], symbol: "arrowtriangle.right.fill")
                    .frame(width: buttonWidth, height: buttonHeight)
                    .position(x: (buttonWidth + gap) * 2 + buttonWidth / 2, y: buttonHeight + gap + buttonHeight / 2)
            }
        }
    }

    private func dpadKey(_ vk: UInt16, symbol: String) -> some View {
        HoldButton(action: { down in
            if down { input.keyDown(vk) } else { input.keyUp(vk) }
        }) {
            Image(systemName: symbol)
                .font(.system(size: 13, weight: .bold))
                .foregroundStyle(.white)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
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
        case .key, .chord, .dpad:
            HStack(spacing: 8) {
                Text(fieldTitle(widget.kind))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwMuted)
                    .frame(width: 46, alignment: .leading)
                TextField(fieldPlaceholder(widget.kind), text: $fieldText)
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
        case .dpad: return "Keys"
        default: return ""
        }
    }

    private func fieldPlaceholder(_ kind: TouchWidgetKind) -> String {
        switch kind {
        case .key: return "E, Space, Shift"
        case .chord: return "Shift+W, Ctrl+Enter"
        case .dpad: return "W, A, S, D"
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
        case .dpad:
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
