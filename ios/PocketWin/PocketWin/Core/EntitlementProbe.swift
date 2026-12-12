import Foundation

/// Reports the entitlements the running binary was actually signed with.
/// A development/ad-hoc signature should carry `get-task-allow`; only a debugger attach
/// (StikDebug) then flips CS_DEBUGGED at runtime, which is what QEMU's TCG needs.
///
/// The probes live in JITHelper.c because the SecTask APIs are not exposed to Swift.
enum EntitlementProbe {
    static var hasGetTaskAllow: Bool {
        pocketwin_has_get_task_allow()
    }

    static var hasDynamicCodesigning: Bool {
        pocketwin_has_dynamic_codesigning()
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
