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
}

enum QEMUCommandLineBuilder {
    static func buildArguments(for config: VMConfiguration) -> [String] {
        let cores = config.jitActive ? max(2, ProcessInfo.processInfo.processorCount - 2) : 1
        var args = [
            "-machine", "q35",
            "-accel", config.jitActive ? "tcg,thread=multi" : "tcg,thread=single",
            "-m", "\(config.memoryMB)M",
            "-smp", "\(cores),sockets=1,cores=\(cores)",
            "-drive", "if=virtio,file=\(config.baseImageURL.path),format=qcow2,cache=writeback",
            "-netdev", "user,id=net0",
            "-device", "virtio-net-pci,netdev=net0",
            "-device", "qxl-vga,vgamem_mb=64",
            "-rtc", "base=localtime",
            "-no-reboot"
        ]
        if config.resolution == .hd900 {
            args.append(contentsOf: ["-global", "qxl-vga.xres=1600", "-global", "qxl-vga.yres=900"])
        }
        return args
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
        #if POCKETWIN_EMBEDDED_QEMU
        return CocoaSpiceQEMUBackend()
        #else
        return PreviewVMBackend()
        #endif
    }
}
