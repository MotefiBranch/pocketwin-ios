import Foundation
import UIKit

enum JITState: Equatable {
    case active
    case inactive
    case stikDebugMissing
}

@MainActor
final class JITManager: ObservableObject {
    @Published private(set) var state: JITState = .inactive
    @Published private(set) var lastCSFlags: UInt32 = 0

    init() {
        refreshStatus()
    }

    func refreshStatus() {
        lastCSFlags = pocketwin_get_cs_flags()
        if pocketwin_is_jit_enabled() {
            state = .active
        } else if !isStikDebugInstalled() {
            state = .stikDebugMissing
        } else {
            state = .inactive
        }
    }

    nonisolated static func buildStikDebugURL(bundleIdentifier: String?) -> URL? {
        guard let bundleID = bundleIdentifier, !bundleID.isEmpty else {
            return nil
        }
        var components = URLComponents()
        components.scheme = "stikjit"
        components.host = "enable-jit"
        components.queryItems = [URLQueryItem(name: "bundle-id", value: bundleID)]
        return components.url
    }

    func isStikDebugInstalled() -> Bool {
        guard let url = Self.buildStikDebugURL(bundleIdentifier: Bundle.main.bundleIdentifier) else {
            return false
        }
        return UIApplication.shared.canOpenURL(url)
    }

    func requestStikDebugJIT(completion: ((Bool) -> Void)? = nil) {
        guard let url = Self.buildStikDebugURL(bundleIdentifier: Bundle.main.bundleIdentifier) else {
            completion?(false)
            return
        }
        guard UIApplication.shared.canOpenURL(url) else {
            state = .stikDebugMissing
            completion?(false)
            return
        }
        UIApplication.shared.open(url, options: [:]) { [weak self] success in
            Task { @MainActor in
                self?.refreshStatus()
                completion?(success)
            }
        }
    }
}
