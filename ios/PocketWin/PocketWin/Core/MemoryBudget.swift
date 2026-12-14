import Foundation

enum MemoryBudget {
    /// Guest RAM ceiling. Jetsam kills an iPhone 12 (4 GB) foreground app at the
    /// per-process limit around 2.35 GB (`per-process-limit` kill logged for
    /// PocketWin at 2404360 KB). `os_proc_available_memory()` reports ~2.3 GB
    /// for a fresh app (limit minus footprint), and halving that floored to
    /// 1024 MB, which made Windows 10 pagefile-thrash (black screen 20+ min).
    /// Measured footprint: guest 1024 + tb 256 = 1638 MB (~360 MB QEMU/Metal
    /// overhead), so 1536 guest + 128 tb ≈ 2.0 GB, ~400 MB under the limit.
    static let maxGuestMB = 1536

    /// tb (128 MB) + QEMU/Metal overhead (~360 MB measured) + headroom under
    /// the jetsam limit. The guest may use what the OS says is available minus
    /// this reserve, rounded down to 256 MB, capped at `maxGuestMB`.
    private static let reserveMB = 768

    static func clamp(requestedMB: Int, availableBytes: UInt64) -> Int {
        let availableMB = Int(availableBytes / (1024 * 1024))
        let usable = max(0, availableMB - reserveMB)
        let ceiling = max(512, min(maxGuestMB, usable / 256 * 256))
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
