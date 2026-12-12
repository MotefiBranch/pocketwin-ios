#ifndef JITHelper_h
#define JITHelper_h

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/// Returns true when the current iOS process has CS_DEBUGGED active (JIT allowed).
bool pocketwin_is_jit_enabled(void);

/// Returns raw csops status flags for diagnostics.
uint32_t pocketwin_get_cs_flags(void);

/// Bytes the process can still allocate before jetsam; 0 when unavailable.
uint64_t pocketwin_available_memory(void);

/// Entitlement probes. SecTask APIs are not exposed to Swift, so they are resolved via dlsym here.
bool pocketwin_has_get_task_allow(void);
bool pocketwin_has_dynamic_codesigning(void);

#ifdef __cplusplus
}
#endif

#endif /* JITHelper_h */
