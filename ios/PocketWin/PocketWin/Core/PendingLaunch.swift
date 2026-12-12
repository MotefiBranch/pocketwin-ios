import Foundation

/// StikDebug relaunches the app when it enables JIT, so the chosen game must survive a cold start.
enum PendingLaunch {
    private static let key = "pocketwin.pendingLaunchGameID"

    static func set(_ id: UUID?) {
        if let id {
            UserDefaults.standard.set(id.uuidString, forKey: key)
        } else {
            UserDefaults.standard.removeObject(forKey: key)
        }
    }

    static func peek() -> UUID? {
        UserDefaults.standard.string(forKey: key).flatMap(UUID.init(uuidString:))
    }

    static func take() -> UUID? {
        let id = peek()
        set(nil)
        return id
    }
}
