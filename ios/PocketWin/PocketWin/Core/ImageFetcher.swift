import Foundation

/// Downloads the base Windows image into the app's System folder over HTTP.
///
/// Two callers are expected:
///  * a debug hook, which passes the URL in the environment so a host machine can
///    stage the multi-gigabyte image without a manual Files copy (`POCKETWIN_IMAGE_URL`);
///  * a future "download image" button in setup.
///
/// The image is written next to its final name with a `.partial` suffix and only
/// moved into place once the transfer finishes, so an interrupted download can
/// never look like a valid base image.
@MainActor
final class ImageFetcher: NSObject, ObservableObject {
    enum State: Equatable {
        case idle
        case downloading(received: Int64, expected: Int64)
        case finished(Int64)
        case failed(String)

        var isDownloading: Bool {
            if case .downloading = self { return true }
            return false
        }
    }

    @Published private(set) var state: State = .idle

    private let destination: URL
    private let fileManager: FileManager
    private var session: URLSession?
    private var expectedBytes: Int64 = 0

    init(destination: URL, fileManager: FileManager = .default) {
        self.destination = destination
        self.fileManager = fileManager
        super.init()
    }

    var progressFraction: Double? {
        guard case let .downloading(received, expected) = state, expected > 0 else { return nil }
        return min(1.0, Double(received) / Double(expected))
    }

    var partialURL: URL {
        destination.appendingPathExtension("partial")
    }

    /// Starts a download when the environment asks for one and no image is present.
    /// Set `POCKETWIN_IMAGE_URL` to a reachable http(s) URL on the host that serves
    /// the image; `POCKETWIN_IMAGE_BYTES` optionally supplies the exact size so
    /// progress can be shown for servers that omit Content-Length.
    @discardableResult
    func startFromEnvironmentIfNeeded() -> Bool {
        let env = ProcessInfo.processInfo.environment
        guard let raw = env["POCKETWIN_IMAGE_URL"]?.trimmingCharacters(in: .whitespacesAndNewlines),
              !raw.isEmpty,
              let url = URL(string: raw),
              url.scheme == "http" || url.scheme == "https" else {
            return false
        }
        if fileManager.fileExists(atPath: destination.path) {
            // Already staged; nothing to do. The setup screen reports the image as present.
            return false
        }
        if let bytes = env["POCKETWIN_IMAGE_BYTES"], let value = Int64(bytes) {
            expectedBytes = value
        }
        start(url: url)
        return true
    }

    func start(url: URL) {
        guard !state.isDownloading else { return }

        try? fileManager.createDirectory(
            at: destination.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try? fileManager.removeItem(at: partialURL)

        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = 60
        config.timeoutIntervalForResource = 60 * 60 * 2
        config.waitsForConnectivity = true
        let session = URLSession(configuration: config, delegate: self, delegateQueue: nil)
        self.session = session

        state = .downloading(received: 0, expected: expectedBytes)
        let task = session.downloadTask(with: url)
        task.resume()
    }

    func cancel() {
        session?.invalidateAndCancel()
        session = nil
        try? fileManager.removeItem(at: partialURL)
        state = .idle
    }

    private func finish(with temporaryURL: URL) {
        do {
            try? fileManager.removeItem(at: destination)
            try fileManager.moveItem(at: temporaryURL, to: destination)
            let size = (try? fileManager.attributesOfItem(atPath: destination.path)[.size] as? NSNumber)?.int64Value ?? 0
            state = .finished(size)
        } catch {
            state = .failed(error.localizedDescription)
        }
        session?.finishTasksAndInvalidate()
        session = nil
    }
}

extension ImageFetcher: URLSessionDownloadDelegate {
    nonisolated func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didFinishDownloadingTo location: URL
    ) {
        // The temporary file is deleted as soon as this callback returns, so move it
        // somewhere stable before hopping back to the main actor.
        let staging = FileManager.default.temporaryDirectory
            .appendingPathComponent("pocketwin-image-\(UUID().uuidString).partial")
        do {
            try FileManager.default.moveItem(at: location, to: staging)
        } catch {
            Task { @MainActor in
                self.state = .failed(error.localizedDescription)
            }
            return
        }

        let http = downloadTask.response as? HTTPURLResponse
        let status = http?.statusCode ?? 0
        Task { @MainActor in
            guard status == 200 || status == 206 else {
                try? FileManager.default.removeItem(at: staging)
                self.state = .failed("Server returned HTTP \(status)")
                return
            }
            self.finish(with: staging)
        }
    }

    nonisolated func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didWriteData bytesWritten: Int64,
        totalBytesWritten: Int64,
        totalBytesExpectedToWrite: Int64
    ) {
        let expected = totalBytesExpectedToWrite > 0 ? totalBytesExpectedToWrite : 0
        Task { @MainActor in
            if expected > 0 { self.expectedBytes = expected }
            self.state = .downloading(received: totalBytesWritten, expected: self.expectedBytes)
        }
    }

    nonisolated func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didCompleteWithError error: Error?
    ) {
        guard let error else { return }
        Task { @MainActor in
            if (error as NSError).code == NSURLErrorCancelled { return }
            self.state = .failed(error.localizedDescription)
            self.session?.finishTasksAndInvalidate()
            self.session = nil
        }
    }
}
