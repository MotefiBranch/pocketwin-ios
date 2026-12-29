import Foundation
import UIKit

enum PWG2MessageType: UInt8 {
    case hello = 0x01
    case ping = 0x02
    case pong = 0x03
    case stopGame = 0x11
    case status = 0x12
    case frame = 0x20
    case audio = 0x21
    case inputKey = 0x30
    case inputMouse = 0x31
    case releaseAll = 0x32
    case inputLock = 0x33
    case error = 0x7F
}

enum PWG2 {
    static let magic: [UInt8] = [0x50, 0x57, 0x47, 0x32] // "PWG2"
    static let headerSize = 9
    static let frameHeaderSize = 12
    static let audioHeaderSize = 6
    static let maxPayload = 32 * 1024 * 1024

    static func encode(type: PWG2MessageType, payload: Data = Data()) -> Data {
        var data = Data(capacity: headerSize + payload.count)
        data.append(contentsOf: magic)
        data.append(type.rawValue)
        var length = UInt32(payload.count).bigEndian
        withUnsafeBytes(of: &length) { data.append(contentsOf: $0) }
        data.append(payload)
        return data
    }

    /// Returns (message type, payload length) for a full 9-byte header, or nil.
    static func decodeHeader(_ header: Data) -> (type: UInt8, length: Int)? {
        guard header.count == headerSize else { return nil }
        let bytes = [UInt8](header)
        guard bytes[0] == magic[0], bytes[1] == magic[1], bytes[2] == magic[2], bytes[3] == magic[3] else {
            return nil
        }
        let length = (Int(bytes[5]) << 24) | (Int(bytes[6]) << 16) | (Int(bytes[7]) << 8) | Int(bytes[8])
        guard length >= 0, length <= maxPayload else { return nil }
        return (bytes[4], length)
    }

    static func decodeJSON(_ payload: Data) -> [String: Any]? {
        guard let object = try? JSONSerialization.jsonObject(with: payload),
              let value = object as? [String: Any] else {
            return nil
        }
        return value
    }
}

enum PWG2DrainResult: Equatable {
    case needMore
    case invalid
    case message(type: UInt8, payload: Data)
}

extension PWG2 {
    /// Extracts one complete message from the front of `buffer`, leaving the
    /// remainder as a zero-based `Data` value. Always slicing relative to the
    /// buffer's own indices avoids out-of-bounds traps after `removeFirst`.
    static func drainOne(from buffer: inout Data) -> PWG2DrainResult {
        guard buffer.count >= headerSize else { return .needMore }
        let header = Data(buffer.prefix(headerSize))
        guard let decoded = decodeHeader(header) else { return .invalid }
        let total = headerSize + decoded.length
        guard buffer.count >= total else { return .needMore }
        let payload = Data(buffer.dropFirst(headerSize).prefix(decoded.length))
        buffer = Data(buffer.dropFirst(total))
        return .message(type: decoded.type, payload: payload)
    }
}

struct PWG2Frame {
    let timestampMs: UInt32
    let captureMs: Float
    let width: Int
    let height: Int
    let jpeg: Data
    let image: UIImage?

    init?(payload: Data) {
        guard payload.count > PWG2.frameHeaderSize else { return nil }
        let header = [UInt8](payload.prefix(PWG2.frameHeaderSize))
        let timestamp = (UInt32(header[0]) << 24) | (UInt32(header[1]) << 16) | (UInt32(header[2]) << 8) | UInt32(header[3])
        let captureBits = (UInt32(header[4]) << 24) | (UInt32(header[5]) << 16) | (UInt32(header[6]) << 8) | UInt32(header[7])
        let width = Int((UInt16(header[8]) << 8) | UInt16(header[9]))
        let height = Int((UInt16(header[10]) << 8) | UInt16(header[11]))
        guard width > 0, height > 0 else { return nil }
        let jpeg = Data(payload.dropFirst(PWG2.frameHeaderSize))
        guard jpeg.count > 4, jpeg[jpeg.startIndex] == 0xFF, jpeg[jpeg.startIndex + 1] == 0xD8 else { return nil }
        self.timestampMs = timestamp
        self.captureMs = Float(bitPattern: captureBits)
        self.width = width
        self.height = height
        self.jpeg = jpeg
        self.image = UIImage(data: jpeg)
    }
}

struct PWG2AudioChunk {
    let sampleRate: Int
    let channels: Int
    let pcm: Data

    init?(payload: Data) {
        guard payload.count > PWG2.audioHeaderSize else { return nil }
        let header = [UInt8](payload.prefix(PWG2.audioHeaderSize))
        let rate = (Int(header[0]) << 24) | (Int(header[1]) << 16) | (Int(header[2]) << 8) | Int(header[3])
        let channels = Int((UInt16(header[4]) << 8) | UInt16(header[5]))
        guard rate >= 8000, rate <= 192000, channels >= 1, channels <= 2 else { return nil }
        let pcm = Data(payload.dropFirst(PWG2.audioHeaderSize))
        guard !pcm.isEmpty else { return nil }
        self.sampleRate = rate
        self.channels = channels
        self.pcm = pcm
    }
}
