import SwiftUI

extension Color {
    static let pwBackground = Color(red: 0.035, green: 0.037, blue: 0.048)
    static let pwSurface = Color(red: 0.085, green: 0.090, blue: 0.112)
    static let pwSurfaceRaised = Color(red: 0.115, green: 0.122, blue: 0.150)
    static let pwAccent = Color(red: 0.58, green: 0.47, blue: 0.98)
    static let pwAccentDeep = Color(red: 0.37, green: 0.28, blue: 0.82)
    static let pwTeal = Color(red: 0.24, green: 0.78, blue: 0.70)
    static let pwMuted = Color.white.opacity(0.58)
    static let pwFaint = Color.white.opacity(0.36)
    static let pwStroke = Color.white.opacity(0.09)
    static let pwCard = Color(red: 0.075, green: 0.080, blue: 0.100)
}

struct PrimaryButtonStyle: ButtonStyle {
    var enabled: Bool = true

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(.headline, design: .rounded))
            .foregroundStyle(enabled ? Color.white : Color.white.opacity(0.45))
            .frame(maxWidth: .infinity)
            .padding(.vertical, 15)
            .background(
                RoundedRectangle(cornerRadius: 14, style: .continuous)
                    .fill(
                        enabled
                            ? LinearGradient(
                                colors: [Color.pwAccent, Color.pwAccentDeep],
                                startPoint: .topLeading,
                                endPoint: .bottomTrailing
                            )
                            : LinearGradient(
                                colors: [Color.pwSurfaceRaised, Color.pwSurfaceRaised],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                    )
            )
            .opacity(configuration.isPressed ? 0.82 : 1)
            .scaleEffect(configuration.isPressed ? 0.985 : 1)
            .animation(.easeOut(duration: 0.12), value: configuration.isPressed)
    }
}

struct SecondaryButtonStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(.subheadline, design: .rounded).weight(.semibold))
            .foregroundStyle(.white.opacity(0.9))
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.pwSurfaceRaised)
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(Color.pwStroke, lineWidth: 1)
                    )
            )
            .opacity(configuration.isPressed ? 0.75 : 1)
    }
}

/// Wraps chips onto as many lines as needed; used for genre/tag chips.
struct FlowLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var maxWidth: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > width {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
            maxWidth = max(maxWidth, x - spacing)
        }
        return CGSize(width: min(maxWidth, width), height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let width = bounds.width
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.minX + width {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            subview.place(
                at: CGPoint(x: x, y: y),
                anchor: .topLeading,
                proposal: ProposedViewSize(width: size.width, height: size.height)
            )
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}
