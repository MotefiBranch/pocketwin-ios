import Foundation
import Network
import SwiftUI
import UIKit

enum PWG1MessageType: UInt8 {
    case hello = 0x01
    case ping = 0x02
    case pong = 0x03
    case launchGame = 0x10
    case stopGame = 0x11
    case status = 0x12
    case frame = 0x20
    case inputKey = 0x30
    case inputMouse = 0x31
    case gpuCmdBatch = 0x40
    case error = 0x7F
}

enum PWG1Packet {
    static let magic: [UInt8] = [0x50, 0x57, 0x47, 0x31] // "PWG1"
    static let headerSize = 9

    static func encode(type: PWG1MessageType, payload: Data = Data()) -> Data {
        var data = Data(magic)
        data.append(type.rawValue)
        var lengthBE = UInt32(payload.count).bigEndian
        withUnsafeBytes(of: &lengthBE) { data.append(contentsOf: $0) }
        data.append(payload)
        return data
    }

    static func decodeHeader(_ header: Data) -> (type: PWG1MessageType, length: Int)? {
        guard header.count == headerSize else { return nil }
        let bytes = [UInt8](header)
        guard bytes[0] == magic[0], bytes[1] == magic[1], bytes[2] == magic[2], bytes[3] == magic[3] else {
            return nil
        }
        guard let msgType = PWG1MessageType(rawValue: bytes[4]) else { return nil }
        let length = (Int(bytes[5]) << 24) | (Int(bytes[6]) << 16) | (Int(bytes[7]) << 8) | Int(bytes[8])
        guard length >= 0 && length <= 32 * 1024 * 1024 else { return nil }
        return (msgType, length)
    }

    static func decodeFrameMeta(_ payload: Data) -> (timestamp: UInt32, gpuMs: Float, jpeg: Data)? {
        guard payload.count > 8 else { return nil }
        let base = payload.startIndex
        let timestamp = (UInt32(payload[base]) << 24)
            | (UInt32(payload[base + 1]) << 16)
            | (UInt32(payload[base + 2]) << 8)
            | UInt32(payload[base + 3])
        let gpuMsBits = (UInt32(payload[base + 4]) << 24)
            | (UInt32(payload[base + 5]) << 16)
            | (UInt32(payload[base + 6]) << 8)
            | UInt32(payload[base + 7])
        let jpeg = Data(payload[(base + 8)..<payload.endIndex])
        return (timestamp, Float(bitPattern: gpuMsBits), jpeg)
    }

    enum PopResult {
        case packet(PWG1MessageType, Data)
        case needMoreData
        case invalidHeader
    }

    static func popPacket(from buffer: inout Data) -> PopResult {
        guard buffer.count >= headerSize else { return .needMoreData }
        let start = buffer.startIndex
        let headerData = buffer[start..<(start + headerSize)]
        guard let (msgType, length) = decodeHeader(headerData) else {
            buffer.removeAll()
            return .invalidHeader
        }
        let total = headerSize + length
        guard buffer.count >= total else { return .needMoreData }
        let payloadStart = start + headerSize
        let payloadEnd = start + total
        let payload = Data(buffer[payloadStart..<payloadEnd])
        // Always rebuild remaining slice so startIndex resets to 0 and old frames are freed.
        if payloadEnd == buffer.endIndex {
            buffer = Data()
        } else {
            buffer = Data(buffer[payloadEnd..<buffer.endIndex])
        }
        return .packet(msgType, payload)
    }
}

enum GPUBridgeSettings {
    static let enabledKey = "gpuBridgeEnabled"
    static let hostKey = "gpuBridgeHost"
    static let portKey = "gpuBridgePort"
    static let autoWakeEnabledKey = "gpuBridgeAutoWakeEnabled"
    static let wakePortKey = "gpuBridgeWakePort"
    static let wakeTokenKey = "gpuBridgeWakeToken"

    static var isEnabled: Bool {
        get { UserDefaults.standard.bool(forKey: enabledKey) }
        set { UserDefaults.standard.set(newValue, forKey: enabledKey) }
    }

    static var host: String {
        get { UserDefaults.standard.string(forKey: hostKey) ?? "192.168.0.11" }
        set { UserDefaults.standard.set(newValue, forKey: hostKey) }
    }

    static var port: UInt16 {
        get {
            let v = UserDefaults.standard.integer(forKey: portKey)
            return v > 0 && v <= 65535 ? UInt16(v) : 9777
        }
        set { UserDefaults.standard.set(Int(newValue), forKey: portKey) }
    }

    static var autoWakeEnabled: Bool {
        get {
            if UserDefaults.standard.object(forKey: autoWakeEnabledKey) == nil {
                return true
            }
            return UserDefaults.standard.bool(forKey: autoWakeEnabledKey)
        }
        set { UserDefaults.standard.set(newValue, forKey: autoWakeEnabledKey) }
    }

    static var wakePort: UInt16 {
        get {
            let v = UserDefaults.standard.integer(forKey: wakePortKey)
            return v > 0 && v <= 65535 ? UInt16(v) : 9778
        }
        set { UserDefaults.standard.set(Int(newValue), forKey: wakePortKey) }
    }

    static var wakeToken: String {
        get { UserDefaults.standard.string(forKey: wakeTokenKey) ?? "" }
        set { UserDefaults.standard.set(newValue.trimmingCharacters(in: .whitespacesAndNewlines), forKey: wakeTokenKey) }
    }
}

struct WakeResponse: Codable, Equatable {
    let ok: Bool
    let started: Bool?
    let alreadyRunning: Bool?
    let port: Int?
    let error: String?
}

enum PWK1WakeCodec {
    static func encodeWakeRequest(token: String) -> Data {
        let obj: [String: String] = ["cmd": "wake", "token": token.trimmingCharacters(in: .whitespacesAndNewlines)]
        var data = (try? JSONSerialization.data(withJSONObject: obj)) ?? Data("{}".utf8)
        data.append(0x0A) // newline delimiter
        return data
    }

    static func decodeWakeResponse(_ data: Data) -> WakeResponse? {
        let trimmed: Data
        if let nl = data.firstIndex(of: 0x0A) {
            trimmed = Data(data[data.startIndex..<nl])
        } else {
            trimmed = data
        }
        return try? JSONDecoder().decode(WakeResponse.self, from: trimmed)
    }
}

struct GPUBridgeHelloInfo: Codable {
    let gpuName: String
    let vramMB: Int?
    let captureBackend: String?
    let lanIP: String?
    let tailscaleIP: String?
}

@MainActor
final class RemoteGPUBridgeBackend: ObservableObject, VMBackend {
    @Published private(set) var state: VMRunState = .stopped {
        didSet { onStateChange?(state) }
    }
    @Published private(set) var statusLog: [String] = []
    @Published fileprivate var currentFrame: UIImage?
    @Published private(set) var lastGPUMs: Float = 0
    @Published fileprivate(set) var hostGPUName: String = ""
    @Published fileprivate var cursorX: Double = 0.5
    @Published fileprivate var cursorY: Double = 0.5

    var onStateChange: ((VMRunState) -> Void)?
    var onLogAppend: ((String) -> Void)?

    private var connection: NWConnection?
    private let queue = DispatchQueue(label: "com.pocketwin.gpubridge")
    private var receiveBuffer = Data()
    private var isStopping = false
    private var attemptedAutoWake = false

    var displayView: AnyView {
        AnyView(RemoteGPUBridgeDisplayView(backend: self))
    }

    func start(config: VMConfiguration) async throws {
        let host = GPUBridgeSettings.host
        let port = NWEndpoint.Port(rawValue: GPUBridgeSettings.port) ?? 9777
        isStopping = false
        attemptedAutoWake = false
        receiveBuffer = Data()
        state = .booting
        connect(config: config, host: host, port: port)
    }

    private func connect(config: VMConfiguration, host: String, port: NWEndpoint.Port) {
        connection?.cancel()
        appendLog("[GPUBridge] Connecting to \(host):\(port)...")

        let conn = NWConnection(host: NWEndpoint.Host(host), port: port, using: .tcp)
        self.connection = conn

        conn.stateUpdateHandler = { [weak self] nwState in
            Task { @MainActor in
                guard let self, !self.isStopping, self.connection === conn else { return }
                switch nwState {
                case .ready:
                    self.appendLog("[GPUBridge] TCP connected; sending HELLO...")
                    let helloPayload: [String: Any] = [
                        "width": config.resolution.width,
                        "height": config.resolution.height,
                        "quality": 70,
                        "stream": true
                    ]
                    if let data = try? JSONSerialization.data(withJSONObject: helloPayload) {
                        self.sendPacket(type: .hello, payload: data)
                    }
                    self.startReceiveLoop()
                case .waiting(let err):
                    self.handleConnectFailure(config: config, host: host, port: port, reason: err.localizedDescription)
                case .failed(let err):
                    self.handleConnectFailure(config: config, host: host, port: port, reason: err.localizedDescription)
                case .cancelled:
                    if !self.isStopping && self.connection === conn {
                        self.state = .stopped
                    }
                default:
                    break
                }
            }
        }
        conn.start(queue: queue)
    }

    private func handleConnectFailure(config: VMConfiguration, host: String, port: NWEndpoint.Port, reason: String) {
        let wakeToken = GPUBridgeSettings.wakeToken
        let wakePort = GPUBridgeSettings.wakePort
        guard !attemptedAutoWake, GPUBridgeSettings.autoWakeEnabled, !wakeToken.isEmpty else {
            appendLog("[GPUBridge] Cannot reach \(host):\(port): \(reason)")
            state = .error("Cannot reach \(host):\(port) — \(reason)")
            return
        }

        attemptedAutoWake = true
        connection?.cancel()
        connection = nil
        appendLog("[GPUBridge] Bridge offline — sending auto-wake to \(host):\(wakePort)...")

        Task { @MainActor in
            let wakeResult = await Self.sendWakeRequest(host: host, port: wakePort, token: wakeToken)
            guard !self.isStopping else { return }
            switch wakeResult {
            case .success(let resp):
                if resp.ok {
                    let note = (resp.alreadyRunning == true) ? "already running" : "started"
                    self.appendLog("[GPUBridge] PC bridge \(note); reconnecting to \(host):\(port)...")
                    self.connect(config: config, host: host, port: port)
                } else {
                    let errMsg = resp.error ?? "Wake rejected by PC"
                    self.appendLog("[GPUBridge] Auto-wake failed: \(errMsg)")
                    self.state = .error("Auto-wake failed: \(errMsg)")
                }
            case .failure(let err):
                self.appendLog("[GPUBridge] Auto-wake unreachable: \(err.localizedDescription)")
                self.state = .error("Bridge offline and wake service unreachable (\(host):\(wakePort))")
            }
        }
    }

    private static func sendWakeRequest(host: String, port: UInt16, token: String) async -> Result<WakeResponse, Error> {
        let nwPort = NWEndpoint.Port(rawValue: port) ?? 9778
        let conn = NWConnection(host: NWEndpoint.Host(host), port: nwPort, using: .tcp)
        let queue = DispatchQueue(label: "com.pocketwin.wake")

        return await withCheckedContinuation { continuation in
            var resumed = false
            let finish: (Result<WakeResponse, Error>) -> Void = { result in
                guard !resumed else { return }
                resumed = true
                conn.cancel()
                continuation.resume(returning: result)
            }

            let timeoutWork = DispatchWorkItem {
                finish(.failure(NSError(domain: "PWK1", code: -1, userInfo: [NSLocalizedDescriptionKey: "Wake request timed out"])))
            }
            queue.asyncAfter(deadline: .now() + 15.0, execute: timeoutWork)

            conn.stateUpdateHandler = { st in
                switch st {
                case .ready:
                    let payload = PWK1WakeCodec.encodeWakeRequest(token: token)
                    conn.send(content: payload, completion: .contentProcessed { sendErr in
                        if let sendErr {
                            timeoutWork.cancel()
                            finish(.failure(sendErr))
                            return
                        }
                        conn.receive(minimumIncompleteLength: 1, maximumLength: 4096) { data, _, _, recvErr in
                            timeoutWork.cancel()
                            if let recvErr {
                                finish(.failure(recvErr))
                                return
                            }
                            if let data, let resp = PWK1WakeCodec.decodeWakeResponse(data) {
                                finish(.success(resp))
                            } else {
                                finish(.failure(NSError(domain: "PWK1", code: -2, userInfo: [NSLocalizedDescriptionKey: "Invalid wake response"])))
                            }
                        }
                    })
                case .failed(let err), .waiting(let err):
                    timeoutWork.cancel()
                    finish(.failure(err))
                default:
                    break
                }
            }
            conn.start(queue: queue)
        }
    }

    func stop() async {
        isStopping = true
        sendPacket(type: .stopGame, payload: Data())
        connection?.cancel()
        connection = nil
        currentFrame = nil
        state = .stopped
        appendLog("[GPUBridge] Disconnected.")
    }

    func sendKeyPress(scancode: UInt16, down: Bool) {
        let vk = Self.scancodeToVK(scancode)
        guard vk > 0 else { return }
        if let data = try? JSONSerialization.data(withJSONObject: ["vk": vk, "down": down]) {
            sendPacket(type: .inputKey, payload: data)
        }
    }

    func sendMouseMove(dx: Int, dy: Int) {
        cursorX = max(0.0, min(1.0, cursorX + Double(dx) / 1280.0))
        cursorY = max(0.0, min(1.0, cursorY + Double(dy) / 720.0))
        if let data = try? JSONSerialization.data(withJSONObject: ["x": cursorX, "y": cursorY, "button": 0]) {
            sendPacket(type: .inputMouse, payload: data)
        }
    }

    func sendMouseAbsolute(normX: Double, normY: Double) {
        cursorX = max(0.0, min(1.0, normX))
        cursorY = max(0.0, min(1.0, normY))
        if let data = try? JSONSerialization.data(withJSONObject: ["x": cursorX, "y": cursorY, "button": 0]) {
            sendPacket(type: .inputMouse, payload: data)
        }
    }

    func sendMouseButton(button: Int, down: Bool) {
        if let data = try? JSONSerialization.data(withJSONObject: ["x": cursorX, "y": cursorY, "button": button, "down": down]) {
            sendPacket(type: .inputMouse, payload: data)
        }
    }

    private func sendPacket(type: PWG1MessageType, payload: Data) {
        guard let conn = connection else { return }
        let pkt = PWG1Packet.encode(type: type, payload: payload)
        conn.send(content: pkt, completion: .contentProcessed { _ in })
    }

    private func startReceiveLoop() {
        guard let conn = connection, !isStopping else { return }
        conn.receive(minimumIncompleteLength: 1, maximumLength: 262_144) { [weak self] data, _, isComplete, err in
            Task { @MainActor in
                guard let self, !self.isStopping else { return }
                if let data, !data.isEmpty {
                    self.receiveBuffer.append(data)
                    self.drainBuffer()
                }
                if isComplete || err != nil {
                    self.state = .stopped
                    return
                }
                self.startReceiveLoop()
            }
        }
    }

    private func drainBuffer() {
        while true {
            switch PWG1Packet.popPacket(from: &receiveBuffer) {
            case .packet(let msgType, let payload):
                handleMessage(type: msgType, payload: payload)
            case .needMoreData:
                return
            case .invalidHeader:
                appendLog("[GPUBridge] Protocol error: invalid PWG1 header.")
                return
            }
        }
    }

    private func handleMessage(type: PWG1MessageType, payload: Data) {
        switch type {
        case .hello:
            if let info = try? JSONDecoder().decode(GPUBridgeHelloInfo.self, from: payload) {
                hostGPUName = info.gpuName
                appendLog("[GPUBridge] Connected to \(info.gpuName) (\(info.captureBackend ?? "host"))")
                state = .running
                // Tell host to launch its configured game (e.g. Post Nut Calamity.exe) if not already running.
                sendPacket(type: .launchGame, payload: Data("{}".utf8))
            }
        case .status:
            let msg = String(data: payload, encoding: .utf8) ?? ""
            appendLog("[GPUBridge] Host status: \(msg)")
        case .frame:
            guard let frame = PWG1Packet.decodeFrameMeta(payload) else { return }
            lastGPUMs = frame.gpuMs
            if let img = UIImage(data: frame.jpeg) {
                currentFrame = img
            }
        case .error:
            let msg = String(data: payload, encoding: .utf8) ?? "Unknown bridge error"
            appendLog("[GPUBridge] Server error: \(msg)")
        default:
            break
        }
    }

    private func appendLog(_ line: String) {
        statusLog.append(line)
        onLogAppend?(line)
    }

    nonisolated static func scancodeToVK(_ scancode: UInt16) -> Int {
        switch scancode {
        case 0x01: return 0x1B // ESC
        case 0x11: return 0x57 // W
        case 0x1E: return 0x41 // A
        case 0x1F: return 0x53 // S
        case 0x20: return 0x44 // D
        case 0x1C: return 0x0D // ENTER
        case 0x39: return 0x20 // SPACE
        default: return 0
        }
    }
}

private struct RemoteGPUBridgeDisplayView: View {
    @ObservedObject var backend: RemoteGPUBridgeBackend

    var body: some View {
        GeometryReader { geo in
            if let img = backend.currentFrame {
                Image(uiImage: img)
                    .resizable()
                    .scaledToFit()
                    .frame(width: geo.size.width, height: geo.size.height)
                    .background(Color.black)
            } else {
                Color.black
                    .overlay {
                        VStack(spacing: 8) {
                            ProgressView()
                                .tint(.indigo)
                            Text(backend.hostGPUName.isEmpty
                                 ? "Connecting to Wi-Fi GPU Bridge..."
                                 : "Waiting for frame from \(backend.hostGPUName)...")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                    }
            }
        }
    }
}
