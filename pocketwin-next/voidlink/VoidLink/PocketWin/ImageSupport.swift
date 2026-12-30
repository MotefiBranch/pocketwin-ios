import CryptoKit
import SwiftUI
import UIKit

/// Two-tier (memory + disk) image cache. Protected bridge images cannot use
/// `AsyncImage` because they require the Authorization header, so they are
/// fetched through `BridgeAPI` and cached here. The disk tier keeps covers and
/// galleries available on a later launch even when the PC is offline.
final class ImageCache: @unchecked Sendable {
    static let shared = ImageCache()

    private let cache = NSCache<NSString, UIImage>()
    private let directory: URL
    private let maxDiskBytes: Int = 160 * 1024 * 1024
    private let trimDiskBytes: Int = 128 * 1024 * 1024

    private init() {
        cache.countLimit = 160
        cache.totalCostLimit = 96 * 1024 * 1024
        let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        directory = base.appendingPathComponent("PocketWinImages", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    func image(for path: String) -> UIImage? {
        if let cached = cache.object(forKey: path as NSString) {
            return cached
        }
        // Offline (or before the PC answers): fall back to the on-disk copy.
        guard let data = try? Data(contentsOf: fileURL(for: path)),
              let decoded = UIImage(data: data)
        else { return nil }
        cache.setObject(decoded, forKey: path as NSString, cost: data.count)
        return decoded
    }

    func store(_ image: UIImage, data: Data, for path: String) {
        cache.setObject(image, forKey: path as NSString, cost: max(data.count, 1))
        let url = fileURL(for: path)
        try? data.write(to: url, options: .atomic)
        pruneIfNeeded()
    }

    private func fileURL(for path: String) -> URL {
        let digest = SHA256.hash(data: Data(path.utf8))
        let name = digest.map { String(format: "%02x", $0) }.joined()
        return directory.appendingPathComponent(name).appendingPathExtension("img")
    }

    private func pruneIfNeeded() {
        let keys: [URLResourceKey] = [.fileSizeKey, .contentModificationDateKey]
        guard let urls = try? FileManager.default.contentsOfDirectory(
            at: directory,
            includingPropertiesForKeys: keys,
            options: [.skipsHiddenFiles]
        ) else { return }
        var entries: [(url: URL, size: Int, modified: Date)] = []
        var total = 0
        for url in urls {
            guard let values = try? url.resourceValues(forKeys: Set(keys)) else { continue }
            let size = values.fileSize ?? 0
            total += size
            entries.append((url, size, values.contentModificationDate ?? .distantPast))
        }
        guard total > maxDiskBytes else { return }
        entries.sort { $0.modified < $1.modified }
        for entry in entries {
            if total <= trimDiskBytes { break }
            try? FileManager.default.removeItem(at: entry.url)
            total -= entry.size
        }
    }
}

struct AuthenticatedImage: View {
    let path: String?
    var contentMode: ContentMode = .fill
    @EnvironmentObject private var app: AppModel
    @SwiftUI.State private var image: UIImage?
    @SwiftUI.State private var failed = false

    init(path: String?, contentMode: ContentMode = .fill) {
        self.path = path
        self.contentMode = contentMode
    }

    var body: some View {
        ZStack {
            if let image {
                Image(uiImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
            } else {
                placeholder
            }
        }
        .clipped()
        .task(id: path) {
            await load()
        }
    }

    @ViewBuilder
    private var placeholder: some View {
        ZStack {
            LinearGradient(
                colors: [Color.pwSurface, Color.pwBackground],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            if failed {
                Image(systemName: "photo")
                    .font(.title3)
                    .foregroundStyle(.white.opacity(0.28))
            } else {
                ProgressView()
                    .tint(.white.opacity(0.35))
            }
        }
    }

    private func load() async {
        guard let path, !path.isEmpty else {
            image = nil
            return
        }
        if let cached = ImageCache.shared.image(for: path) {
            image = cached
            failed = false
            return
        }
        guard let api = app.api else {
            failed = true
            return
        }
        failed = false
        do {
            let data = try await api.imageData(path: path)
            guard !Task.isCancelled, let decoded = UIImage(data: data) else { return }
            ImageCache.shared.store(decoded, data: data, for: path)
            image = decoded
        } catch {
            if !Task.isCancelled {
                failed = true
            }
        }
    }
}

struct CoverPlaceholder: View {
    let title: String
    var compact = false

    var body: some View {
        ZStack {
            LinearGradient(colors: palette, startPoint: .topLeading, endPoint: .bottomTrailing)
            VStack(spacing: compact ? 2 : 8) {
                Text(initials)
                    .font(.system(size: compact ? 20 : 34, weight: .bold, design: .rounded))
                    .foregroundStyle(.white.opacity(0.9))
                if !compact {
                    Image(systemName: "gamecontroller.fill")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.45))
                }
            }
            .padding(8)
        }
    }

    private var initials: String {
        let words = title
            .split(whereSeparator: { $0.isWhitespace || $0 == ":" || $0 == "-" || $0 == "_" })
            .prefix(2)
        let letters = words.compactMap { $0.first }.map { String($0).uppercased() }.joined()
        return letters.isEmpty ? "PW" : letters
    }

    private var palette: [Color] {
        var hash: UInt64 = 5381
        for scalar in title.unicodeScalars {
            hash = (hash &* 33) &+ UInt64(scalar.value)
        }
        let hue = Double(hash % 360) / 360.0
        let second = (hue + 0.09).truncatingRemainder(dividingBy: 1)
        return [
            Color(hue: hue, saturation: 0.46, brightness: 0.42),
            Color(hue: second, saturation: 0.52, brightness: 0.22),
        ]
    }
}
