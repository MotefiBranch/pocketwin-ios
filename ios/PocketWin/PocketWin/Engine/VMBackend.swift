import Foundation
import SwiftUI

enum VMRunState: Equatable {
    case stopped
    case booting
    case running
    case error(String)
}

struct VMConfiguration {
    let baseImageURL: URL
    let memoryMB: Int
    let resolution: VirtualResolution
    let jitActive: Bool
    let sharedPort: UInt16
}

@MainActor
protocol VMBackend: AnyObject {
    var state: VMRunState { get }
    var statusLog: [String] { get }
    var displayView: AnyView { get }
    var onStateChange: ((VMRunState) -> Void)? { get set }
    var onLogAppend: ((String) -> Void)? { get set }

    func start(config: VMConfiguration) async throws
    func stop() async
    func sendKeyPress(scancode: UInt16, down: Bool)
    func sendMouseMove(dx: Int, dy: Int)
    func sendMouseButton(button: Int, down: Bool)
    func sendMouseAbsolute(normX: Double, normY: Double)
}

extension VMBackend {
    func sendMouseAbsolute(normX: Double, normY: Double) {}
}

enum VMPreflight {
    enum Decision: Equatable {
        case ready
        case blockedJIT
        case blockedBaseImage
    }

    static func evaluate(jitActive: Bool, hasBaseImage: Bool, remoteGPUBridge: Bool = false) -> Decision {
        if remoteGPUBridge { return .ready }
        if !hasBaseImage { return .blockedBaseImage }
        if !jitActive { return .blockedJIT }
        return .ready
    }
}

enum QEMUCommandLineBuilder {
    static func buildArguments(for config: VMConfiguration) -> [String] {
        // MTTCG pays off for two vCPUs; past three the TCG contention eats the gain.
        let cores = config.jitActive
            ? min(4, max(2, ProcessInfo.processInfo.activeProcessorCount - 2))
            : 1
        // UTM's iOS build rule for a non-entitled (debugger-enabled) JIT:
        // split-wx=on uses the fork's mach_vm_remap mirror; plain MAP_JIT faults
        // with EINVAL. UTM sizes tb at memory/4, but that pushed the jetsam
        // footprint too close to the ~2.35 GB limit once guest RAM went to
        // 1536 MB, so tb is capped at 128 MB (measured enough for Windows boot).
        let tbSizeMiB = max(64, min(128, config.memoryMB / 8))
        return [
            "-display", "none",
            "-machine", "q35",
            "-accel", config.jitActive
                ? "tcg,thread=multi,tb-size=\(tbSizeMiB),split-wx=on"
                : "tcg,thread=single,tb-size=\(tbSizeMiB),split-wx=on",
            "-cpu", "max",
            "-m", "\(config.memoryMB)M",
            "-smp", "\(cores),sockets=1,cores=\(cores)",
            "-drive", "id=disk0,if=none,file=\(config.baseImageURL.path),format=qcow2,cache=writeback",
            "-device", "ide-hd,drive=disk0,bus=ide.0",
            "-netdev", "user,id=net0",
            "-device", "e1000,netdev=net0",
            "-vga", "qxl",
            "-global", "qxl-vga.xres=\(config.resolution.width)",
            "-global", "qxl-vga.yres=\(config.resolution.height)",
            "-global", "qxl-vga.vgamem_mb=64",
            "-rtc", "base=localtime"
            // No -no-reboot: it kills the VM on any guest reset (e.g. Windows finishing setup).
        ]
    }
}

@MainActor
final class PreviewVMBackend: VMBackend {
    private(set) var state: VMRunState = .stopped {
        didSet { onStateChange?(state) }
    }
    private(set) var statusLog: [String] = []
    var onStateChange: ((VMRunState) -> Void)?
    var onLogAppend: ((String) -> Void)?

    var displayView: AnyView {
        AnyView(Color.black)
    }

    func start(config: VMConfiguration) async throws {
        state = .booting
        appendLog("[PreviewVM] Validating base image: \(config.baseImageURL.lastPathComponent)")
        appendLog("[PreviewVM] JIT active: \(config.jitActive)")
        appendLog("[PreviewVM] WebDAV Z:\\ exposed on host port \(config.sharedPort)")
        try? await Task.sleep(nanoseconds: 250_000_000)
        state = .running
        appendLog("[PocketWinShell] Booted stripped Windows shell; launching target game.exe...")
    }

    func stop() async {
        appendLog("[PreviewVM] VM halted.")
        state = .stopped
    }

    func sendKeyPress(scancode: UInt16, down: Bool) {
        appendLog("[Input] Key 0x\(String(scancode, radix: 16)) \(down ? "DOWN" : "UP")")
    }

    func sendMouseMove(dx: Int, dy: Int) {}

    func sendMouseButton(button: Int, down: Bool) {
        appendLog("[Input] Mouse btn \(button) \(down ? "DOWN" : "UP")")
    }

    private func appendLog(_ line: String) {
        statusLog.append(line)
        onLogAppend?(line)
    }
}

enum VMBackendFactory {
    @MainActor
    static func makeDefault() -> VMBackend {
        if GPUBridgeSettings.isEnabled {
            return RemoteGPUBridgeBackend()
        }
        #if POCKETWIN_EMBEDDED_QEMU
        return CocoaSpiceQEMUBackend()
        #else
        return PreviewVMBackend()
        #endif
    }
}
