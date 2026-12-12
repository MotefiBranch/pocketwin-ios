import Foundation
import Security

/// Reads the entitlements the running binary was actually signed with.
/// A development/ad-hoc signature should carry `get-task-allow`; only a debugger attach
/// (StikDebug) then flips CS_DEBUGGED at runtime, which is what QEMU's TCG needs.
enum EntitlementProbe {
    static func value(for key: String) -> Any? {
        guard let task = SecTaskCreateFromSelf(nil) else { return nil }
        return SecTaskCopyValueForEntitlement(task, key as CFString, nil)
    }

    static var hasGetTaskAllow: Bool {
        (value(for: "get-task-allow") as? Bool) ?? false
    }

    static var hasDynamicCodesigning: Bool {
        (value(for: "dynamic-codesigning") as? Bool) ?? false
    }

    static func summary() -> String {
        let flags = pocketwin_get_cs_flags()
        return String(
            format: "get-task-allow=%@ dynamic-codesigning=%@ cs_flags=0x%08X debugged=%@",
            hasGetTaskAllow ? "YES" : "NO",
            hasDynamicCodesigning ? "YES" : "NO",
            flags,
            pocketwin_is_jit_enabled() ? "YES" : "NO"
        )
    }
}
