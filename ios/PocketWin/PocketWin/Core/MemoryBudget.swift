import Foundation

enum MemoryBudget {
    /// Guest RAM ceiling. Jetsam kills an iPhone 12 (4 GB) foreground app at the
    /// per-process limit around 2.35 GB (`per-process-limit` kill logged for
    /// PocketWin at 2404360 KB), while `os_proc_available_memory()` reports most
    /// of device RAM (~3.7 GB), so halving it gave 1792 MB guest + 448 MB TCG
    /// tb-size + QEMU/Metal overhead and got the app killed. 1024 MB guest
    /// (tb-size 256 MB) keeps the footprint around 1.4 GB.
    static let maxGuestMB = 1024

    /// Never request more than half of what the OS says the process can still
    /// allocate, rounded down to 256 MB, and never more than `maxGuestMB`.
    static func clamp(requestedMB: Int, availableBytes: UInt64) -> Int {
        let availableMB = Int(availableBytes / (1024 * 1024))
        let ceiling = max(512, min(maxGuestMB, (availableMB / 2) / 256 * 256))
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
