import AVFoundation
import Combine
import Foundation
import Network
import UIKit

struct StreamEndpoint {
    let host: String
    let port: UInt16
    let token: String
}

enum StreamState: Equatable {
    case idle
    case connecting
    case waiting
    case streaming
    case stopped(String)
    case failed(String)

    var isLive: Bool {
        switch self {
        case .connecting, .waiting, .streaming: return true
        default: return false
        }
    }

    var label: String {
        switch self {
        case .idle: return "Idle"
        case .connecting: return "Connecting…"
        case .waiting: return "Waiting"
        case .streaming: return "Live"
        case .stopped(let message): return message
        case .failed(let message): return message
        }
    }
}

/// Bounded-jitter audio player for PCM s16le interleaved chunks from PWG2.
final class StreamAudioPlayer {
    private var engine: AVAudioEngine?
    private var player: AVAudioPlayerNode?
    private var format: AVAudioFormat?
    private let lock = NSLock()
    private var pendingFrames = 0
    private let maxLeadSeconds: Double = 0.35

    var isActive: Bool {
        lock.lock()
        defer { lock.unlock() }
        return engine?.isRunning == true
    }

    func enqueue(sampleRate: Int, channels: Int, pcm: Data) {
        let bytesPerFrame = max(1, channels * MemoryLayout<Int16>.size)
        let frameCount = pcm.count / bytesPerFrame
        guard frameCount > 0 else { return }
        guard ensureStarted(sampleRate: sampleRate, channels: channels) else { return }
        guard let player, let format else { return }

        lock.lock()
        let maxLeadFrames = Int(Double(sampleRate) * maxLeadSeconds)
        if pendingFrames > maxLeadFrames {
            lock.unlock()
            return
        }
        pendingFrames += frameCount
        lock.unlock()

        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frameCount)) else {
            lock.lock(); pendingFrames -= frameCount; lock.unlock()
            return
        }
        buffer.frameLength = AVAudioFrameCount(frameCount)
        guard let floatData = buffer.floatChannelData else {
            lock.lock(); pendingFrames -= frameCount; lock.unlock()
            return
        }
        let scale: Float = 1.0 / 32768.0
        pcm.withUnsafeBytes { raw in
            guard let base = raw.bindMemory(to: UInt8.self).baseAddress else { return }
            for frame in 0..<frameCount {
                for channel in 0..<channels {
                    let offset = (frame * channels + channel) * 2
                    let lo = UInt16(base[offset])
                    let hi = UInt16(base[offset + 1]) << 8
                    let sample = Int16(bitPattern: lo | hi)
                    floatData[channel][frame] = Float(sample) * scale
                }
            }
        }
        player.scheduleBuffer(buffer, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            guard let self else { return }
            self.lock.lock()
            self.pendingFrames = max(0, self.pendingFrames - frameCount)
            self.lock.unlock()
        }
    }

    private func ensureStarted(sampleRate: Int, channels: Int) -> Bool {
        if let format, let engine, engine.isRunning,
           Int(format.sampleRate) == sampleRate, Int(format.channelCount) == channels {
            return true
        }
        stop()
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default, options: [.mixWithOthers])
            try session.setActive(true)
            let engine = AVAudioEngine()
            let player = AVAudioPlayerNode()
            guard let format = AVAudioFormat(
                commonFormat: .pcmFormatFloat32,
                sampleRate: Double(sampleRate),
                channels: AVAudioChannelCount(channels),
                interleaved: false
            ) else { return false }
            engine.attach(player)
            engine.connect(player, to: engine.mainMixerNode, format: format)
            engine.prepare()
            try engine.start()
            player.play()
            self.engine = engine
            self.player = player
            self.format = format
            return true
        } catch {
            NSLog("[PocketWin] Audio failed to start: %@", error.localizedDescription)
            stop()
            return false
        }
    }

    func stop() {
        player?.stop()
        engine?.stop()
        player = nil
        engine = nil
        format = nil
        lock.lock()
        pendingFrames = 0
        lock.unlock()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }
}

/// Reference-counts held virtual keys across touch controls.
///
/// A D-pad/joystick can hold W while a Shift+W chord (dash) also presses and
/// releases W. Releasing the chord must not send a key-up for W while the
/// direction control still holds it.
struct KeyHoldTracker {
    private var counts: [UInt16: Int] = [:]

    mutating func press(_ vk: UInt16) -> Bool {
        if let count = counts[vk], count > 0 {
            counts[vk] = count + 1
            return false
        }
        counts[vk] = 1
        return true
    }

    mutating func release(_ vk: UInt16) -> Bool {
        guard let count = counts[vk] else { return true }
        if count > 1 {
            counts[vk] = count - 1
            return false
        }
        counts.removeValue(forKey: vk)
        return true
    }

    mutating func reset() {
        counts.removeAll()
    }
}

final class StreamSession: ObservableObject {
    @Published private(set) var state: StreamState = .idle
    @Published private(set) var image: UIImage?
    @Published private(set) var statusLine = "Ready"
    @Published private(set) var infoLine = ""
    @Published private(set) var audioActive = false
    @Published private(set) var fpsEstimate = 0
    @Published private(set) var inputLocked = true

    private struct StartRequest {
        let endpoint: StreamEndpoint
        let gameID: String
        let gameTitle: String
        let size: CGSize
        let fps: Int
        let quality: Int
        let audioEnabled: Bool
    }

    private var connection: NWConnection?
    private var helloReceived = false
    private let queue = DispatchQueue(label: "com.pocketwin.next.stream")
    private var received = Data()
    private var stopping = true
    private var stopRequested = false
    private let audio = StreamAudioPlayer()
    private var connectTimeout: DispatchWorkItem?
    private var token = UUID()
    private var frameTimes: [TimeInterval] = []
    private var lastRequest: StartRequest?
    private var heldKeys = KeyHoldTracker()

    var canSendInput: Bool {
        if case .streaming = state { return true }
        return false
    }

    // MARK: - Lifecycle

    func start(
        endpoint: StreamEndpoint,
        gameID: String,
        gameTitle: String = "",
        size: CGSize = CGSize(width: 1280, height: 720),
        fps: Int = 30,
        quality: Int = 72,
        audioEnabled: Bool = true
    ) {
        stop()
        stopping = false
        stopRequested = false
        let newToken = UUID()
        token = newToken
        state = .connecting
        inputLocked = true
        helloReceived = false
        statusLine = "Connecting to \(endpoint.host):\(endpoint.port)…"
        infoLine = ""
        image = nil
        fpsEstimate = 0
        frameTimes = []
        received = Data()
        lastRequest = StartRequest(
            endpoint: endpoint,
            gameID: gameID,
            gameTitle: gameTitle,
            size: size,
            fps: fps,
            quality: quality,
            audioEnabled: audioEnabled
        )

        guard let port = NWEndpoint.Port(rawValue: endpoint.port) else {
            fail("The stream port is not valid.")
            return
        }
        let width = max(320, Int(size.width.rounded()))
        let height = max(240, Int(size.height.rounded()))
        let startupLine = gameTitle.isEmpty
            ? "Starting the game on your PC…"
            : "Starting \(gameTitle) on your PC…"

        let conn = NWConnection(host: NWEndpoint.Host(endpoint.host), port: port, using: .tcp)
        connection = conn

        let timeoutWork = DispatchWorkItem { [weak self] in
            Task { @MainActor in
                guard let self, self.token == newToken, self.state == .connecting else { return }
                self.fail("The PC did not answer the stream connection. Check the bridge and Wi-Fi.")
            }
        }
        connectTimeout = timeoutWork
        queue.asyncAfter(deadline: .now() + 12, execute: timeoutWork)

        conn.stateUpdateHandler = { [weak self] nwState in
            Task { @MainActor in
                guard let self, self.token == newToken, !self.stopping else { return }
                switch nwState {
                case .ready:
                    self.connectTimeout?.cancel()
                    self.state = .waiting
                    self.statusLine = startupLine
                    self.sendJSON(.hello, [
                        "token": endpoint.token,
                        "gameId": gameID,
                        "width": width,
                        "height": height,
                        "fps": fps,
                        "quality": quality,
                        "audio": audioEnabled
                    ])
                    self.receiveNext(conn, expected: newToken)
                case .waiting(let error):
                    self.state = .waiting
                    self.statusLine = "Waiting for PC… \(error.localizedDescription)"
                case .failed(let error):
                    self.fail(error.localizedDescription)
                case .cancelled:
                    if !self.stopping, self.token == newToken, !self.stopRequested {
                        self.fail("The stream connection closed.")
                    }
                default:
                    break
                }
            }
        }
        conn.start(queue: queue)
    }

    /// Reconnect with the last endpoint/game, used by the Try again/Reconnect buttons.
    func retry() {
        guard let request = lastRequest else { return }
        start(
            endpoint: request.endpoint,
            gameID: request.gameID,
            gameTitle: request.gameTitle,
            size: request.size,
            fps: request.fps,
            quality: request.quality,
            audioEnabled: request.audioEnabled
        )
    }

    /// Leave the stream; the PC keeps the game running for PC keyboard/mouse play.
    func disconnect() {
        // A stop-game request is still in flight; let its completion stop the
        // session so the packet has a chance to reach the PC.
        if stopRequested { return }
        stop()
    }

    /// Ask the PC to stop the game and close the stream.
    func stopGame() {
        guard state.isLive, let conn = connection else {
            stop()
            return
        }
        stopRequested = true
        let sentToken = token
        let packet = PWG2.encode(type: .stopGame, payload: Data("{}".utf8))
        conn.send(content: packet, completion: .contentProcessed { [weak self] _ in
            Task { @MainActor in
                guard let self, self.token == sentToken, self.stopRequested else { return }
                self.stop()
            }
        })
        queue.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            Task { @MainActor in
                guard let self, self.token == sentToken, self.stopRequested else { return }
                self.stop()
            }
        }
    }

    private func stop() {
        stopping = true
        stopRequested = false
        token = UUID()
        connectTimeout?.cancel()
        connectTimeout = nil
        connection?.cancel()
        connection = nil
        heldKeys.reset()
        audio.stop()
        audioActive = false
        image = nil
        received = Data()
        if state != .idle {
            state = .stopped("Stream stopped.")
            statusLine = "Stream stopped."
        }
    }

    /// The PC ended the session on its own (game stopped or exited). The
    /// connection is closed here; no error is shown because this is expected.
    private func finish(_ message: String) {
        stopping = true
        stopRequested = false
        token = UUID()
        connectTimeout?.cancel()
        connectTimeout = nil
        connection?.cancel()
        connection = nil
        heldKeys.reset()
        audio.stop()
        audioActive = false
        state = .stopped(message)
        statusLine = message
    }

    private func fail(_ message: String) {
        guard !stopping else { return }
        stopping = true
        stopRequested = false
        token = UUID()
        connectTimeout?.cancel()
        connectTimeout = nil
        connection?.cancel()
        connection = nil
        heldKeys.reset()
        audio.stop()
        audioActive = false
        state = .failed(message)
        statusLine = message
    }

    // MARK: - Receiving

    private func receiveNext(_ conn: NWConnection, expected: UUID) {
        conn.receive(minimumIncompleteLength: 1, maximumLength: 512 * 1024) { [weak self] data, _, isComplete, error in
            Task { @MainActor in
                guard let self, self.token == expected, !self.stopping else { return }
                if let data, !data.isEmpty {
                    self.received.append(data)
                    self.drainBuffer()
                }
                if let error {
                    self.fail(error.localizedDescription)
                    return
                }
                if isComplete {
                    if self.stopRequested {
                        self.stop()
                    } else if self.state == .streaming || self.state == .waiting {
                        self.stopping = true
                        self.heldKeys.reset()
                        self.state = .stopped("The PC closed the stream.")
                    } else {
                        self.fail("The PC closed the connection.")
                    }
                    return
                }
                self.receiveNext(conn, expected: expected)
            }
        }
    }

    private func drainBuffer() {
        while received.count >= PWG2.headerSize {
            switch PWG2.drainOne(from: &received) {
            case .needMore:
                return
            case .invalid:
                fail("The PC sent an invalid stream packet.")
                return
            case .message(let rawType, let payload):
                guard let type = PWG2MessageType(rawValue: rawType) else { continue }
                handle(type, payload)
                if stopping { return }
            }
        }
    }

    private func handle(_ type: PWG2MessageType, _ payload: Data) {
        switch type {
        case .frame:
            guard let frame = PWG2Frame(payload: payload), let frameImage = frame.image else { return }
            image = frameImage
            state = .streaming
            statusLine = ""
            let now = Date().timeIntervalSinceReferenceDate
            frameTimes.append(now)
            frameTimes.removeAll { now - $0 > 1.5 }
            fpsEstimate = Int((Double(frameTimes.count) / 1.5).rounded())

        case .audio:
            guard let chunk = PWG2AudioChunk(payload: payload) else { return }
            audio.enqueue(sampleRate: chunk.sampleRate, channels: chunk.channels, pcm: chunk.pcm)
            let active = audio.isActive
            if active != audioActive { audioActive = active }

        case .status:
            guard let object = PWG2.decodeJSON(payload) else { return }
            let statusState = object["state"] as? String ?? ""
            switch statusState {
            case "streaming":
                let title = object["title"] as? String ?? ""
                let cw = (object["clientWidth"] as? NSNumber)?.intValue ?? 0
                let ch = (object["clientHeight"] as? NSNumber)?.intValue ?? 0
                infoLine = cw > 0 && ch > 0 ? "\(title) · \(cw)×\(ch)" : title
                if image == nil { statusLine = "Capturing \(title)…" }
            case "stopped":
                let reason = object["reason"] as? String ?? ""
                let message = reason == "stopped by phone" ? "Game stopped." : "Stream session ended."
                finish(message)
            case "game_exited":
                finish("The game exited on your PC.")
            case "error":
                statusLine = object["message"] as? String ?? "Capture error on the PC."
            default:
                break
            }

        case .error:
            let message = PWG2.decodeJSON(payload)?["message"] as? String ?? "The PC rejected the stream request."
            fail(message)

        case .hello:
            // The session starts locked to the game; tell the bridge so the
            // real PC pointer and keyboard target the hidden game window.
            helloReceived = true
            sendInputLock()

        case .ping, .pong:
            break

        default:
            break
        }
    }

    // MARK: - Sending

    private func sendPacket(_ type: PWG2MessageType, _ payload: Data = Data()) {
        guard let conn = connection else { return }
        let packet = PWG2.encode(type: type, payload: payload)
        conn.send(content: packet, completion: .contentProcessed { _ in })
    }

    private func sendJSON(_ type: PWG2MessageType, _ object: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: object) else { return }
        sendPacket(type, data)
    }

    private func clamp01(_ value: Double) -> Double {
        min(1.0, max(0.0, value))
    }

    // MARK: - Input

    func sendKey(vk: UInt16, down: Bool) {
        let shouldSend = down ? heldKeys.press(vk) : heldKeys.release(vk)
        guard shouldSend else { return }
        sendJSON(.inputKey, ["vk": Int(vk), "down": down])
    }

    func movePointer(x: Double, y: Double) {
        sendJSON(.inputMouse, ["x": clamp01(x), "y": clamp01(y)])
    }

    func clickPointer(x: Double, y: Double, button: Int, down: Bool) {
        sendJSON(.inputMouse, [
            "x": clamp01(x), "y": clamp01(y), "button": button, "down": down
        ])
    }

    func moveRelative(dx: Int, dy: Int) {
        sendJSON(.inputMouse, ["relative": true, "dx": dx, "dy": dy])
    }

    func sendMouse(_ object: [String: Any]) {
        sendJSON(.inputMouse, object)
    }

    func sendWheel(_ delta: Int) {
        sendJSON(.inputMouse, ["wheel": delta])
    }

    func releaseAllInputs() {
        heldKeys.reset()
        sendPacket(.releaseAll, Data("{}".utf8))
    }

    /// Lock mouse and keyboard to the game window, or let them reach the PC.
    func setInputLocked(_ locked: Bool) {
        guard inputLocked != locked else { return }
        inputLocked = locked
        sendInputLock()
    }

    private func sendInputLock() {
        guard helloReceived, !stopping, connection != nil else { return }
        sendJSON(.inputLock, ["locked": inputLocked])
    }
}
