import SwiftUI

struct ImageViewerView: View {
    let images: [GameImage]
    @SwiftUI.State private var index: Int
    @Environment(\.dismiss) private var dismiss

    init(images: [GameImage], initialIndex: Int) {
        self.images = images
        let clamped = min(max(initialIndex, 0), max(images.count - 1, 0))
        _index = SwiftUI.State(initialValue: clamped)
    }

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            TabView(selection: $index) {
                ForEach(images.indices, id: \.self) { position in
                    AuthenticatedImage(path: images[position].displayPath, contentMode: .fit)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .tag(position)
                }
            }
            .tabViewStyle(.page(indexDisplayMode: .never))
            .ignoresSafeArea()
        }
        .overlay(alignment: .top) {
            HStack {
                Text(images.isEmpty ? "" : "\(index + 1) of \(images.count)")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.9))
                    .padding(.horizontal, 11)
                    .padding(.vertical, 7)
                    .background(.black.opacity(0.5), in: Capsule())
                Spacer()
                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.body.weight(.bold))
                        .foregroundStyle(.white)
                        .frame(width: 38, height: 38)
                        .background(.black.opacity(0.55), in: Circle())
                        .overlay(Circle().stroke(.white.opacity(0.16), lineWidth: 1))
                }
                .accessibilityLabel("Close gallery")
            }
            .padding(.horizontal, 16)
            .padding(.top, 10)
        }
        .statusBarHidden()
    }
}
