import Foundation

enum MemoryBudget {
    /// Never request more than half of what the OS says the process can still allocate,
    /// rounded down to 256 MB and clamped to [512, 3072].
    static func clamp(requestedMB: Int, availableBytes: UInt64) -> Int {
        let availableMB = Int(availableBytes / (1024 * 1024))
        let ceiling = max(512, min(3072, (availableMB / 2) / 256 * 256))
        return max(512, min(requestedMB, ceiling))
    }

    static func recommendedMB() -> Int {
        let available = pocketwin_available_memory()
        if available > 0 {
            return clamp(requestedMB: 3072, availableBytes: available)
        }
        let physicalMB = Int(ProcessInfo.processInfo.physicalMemory / (1024 * 1024))
        return max(512, min(2048, physicalMB / 3))
    }
}
