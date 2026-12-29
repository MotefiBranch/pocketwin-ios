import XCTest
@testable import PocketWin

final class RemoteGPUBridgeTests: XCTestCase {
    func testEncodeDecodeRoundTrip() {
        let payload = Data("{\"width\":1280}".utf8)
        let packet = PWG1Packet.encode(type: .hello, payload: payload)
        XCTAssertEqual(packet.count, PWG1Packet.headerSize + payload.count)
        let header = packet.prefix(PWG1Packet.headerSize)
        let decoded = PWG1Packet.decodeHeader(header)
        XCTAssertEqual(decoded?.type, .hello)
        XCTAssertEqual(decoded?.length, payload.count)
    }

    func testRejectsBadMagicHeader() {
        let bad = Data([0x00, 0x01, 0x02, 0x03, 0x01, 0x00, 0x00, 0x00, 0x00])
        XCTAssertNil(PWG1Packet.decodeHeader(bad))
    }

    func testScancodeToVKMapping() {
        XCTAssertEqual(RemoteGPUBridgeBackend.scancodeToVK(0x11), 0x57) // W
        XCTAssertEqual(RemoteGPUBridgeBackend.scancodeToVK(0x39), 0x20) // SPACE
        XCTAssertEqual(RemoteGPUBridgeBackend.scancodeToVK(0x01), 0x1B) // ESC
    }

    func testPreflightBypassesLocalRequirementsForWiFiBridge() {
        XCTAssertEqual(
            VMPreflight.evaluate(jitActive: false, hasBaseImage: false, remoteGPUBridge: true),
            .ready
        )
        XCTAssertEqual(
            VMPreflight.evaluate(jitActive: false, hasBaseImage: false, remoteGPUBridge: false),
            .blockedBaseImage
        )
    }

    func testDecodeFrameMetaHandlesUnalignedSlices() {
        var backing = Data([0xAA]) // Force 1-byte misalignment
        let ts: UInt32 = 0x12345678
        let gpuMs: Float = 6.25
        let jpeg = Data([0xFF, 0xD8, 0xFF, 0xD9])
        backing.append(contentsOf: withUnsafeBytes(of: ts.bigEndian) { Array($0) })
        backing.append(contentsOf: withUnsafeBytes(of: gpuMs.bitPattern.bigEndian) { Array($0) })
        backing.append(jpeg)

        let unalignedSlice = backing[1..<backing.endIndex]
        let decoded = PWG1Packet.decodeFrameMeta(unalignedSlice)
        XCTAssertNotNil(decoded)
        XCTAssertEqual(decoded?.timestamp, ts)
        XCTAssertEqual(decoded?.gpuMs, gpuMs)
        XCTAssertEqual(decoded?.jpeg, jpeg)
    }

    func testPopPacketMultiPacketAndFragmentedStream() {
        let p1 = PWG1Packet.encode(type: .hello, payload: Data("{\"gpuName\":\"RTX 2060\"}".utf8))
        let p2 = PWG1Packet.encode(type: .status, payload: Data("{\"ok\":true}".utf8))
        var framePayload = Data()
        framePayload.append(contentsOf: withUnsafeBytes(of: UInt32(99).bigEndian) { Array($0) })
        framePayload.append(contentsOf: withUnsafeBytes(of: Float(4.5).bitPattern.bigEndian) { Array($0) })
        framePayload.append(contentsOf: [0xFF, 0xD8, 0xFF, 0xD9])
        let p3 = PWG1Packet.encode(type: .frame, payload: framePayload)

        let combined = p1 + p2 + p3
        var buf = Data()
        var decodedTypes: [PWG1MessageType] = []

        // Feed 3 bytes at a time to exercise partial reads and repeated startIndex shifts.
        var offset = 0
        while offset < combined.count {
            let end = min(offset + 3, combined.count)
            buf.append(combined[offset..<end])
            offset = end
            var keepDraining = true
            while keepDraining {
                switch PWG1Packet.popPacket(from: &buf) {
                case .packet(let t, let payload):
                    decodedTypes.append(t)
                    if t == .frame {
                        XCTAssertNotNil(PWG1Packet.decodeFrameMeta(payload))
                    }
                case .needMoreData:
                    keepDraining = false
                case .invalidHeader:
                    XCTFail("Unexpected invalid header")
                    keepDraining = false
                }
            }
        }
        XCTAssertEqual(decodedTypes, [.hello, .status, .frame])
        XCTAssertTrue(buf.isEmpty)
    }

    func testWakeCodecRoundTrip() {
        let req = PWK1WakeCodec.encodeWakeRequest(token: " abc123 ")
        XCTAssertEqual(req.last, 0x0A)
        let parsed = try? JSONSerialization.jsonObject(with: req.dropLast()) as? [String: String]
        XCTAssertEqual(parsed?["cmd"], "wake")
        XCTAssertEqual(parsed?["token"], "abc123")

        let respData = Data("{\"ok\":true,\"started\":true,\"port\":9777}\n".utf8)
        let resp = PWK1WakeCodec.decodeWakeResponse(respData)
        XCTAssertEqual(resp, WakeResponse(ok: true, started: true, alreadyRunning: nil, port: 9777, error: nil))
    }

    func testDecodeAudioChunkHandlesUnalignedSlices() {
        var backing = Data([0x55]) // 1-byte misalignment
        backing.append(contentsOf: withUnsafeBytes(of: UInt32(48000).bigEndian) { Array($0) })
        backing.append(contentsOf: withUnsafeBytes(of: UInt16(2).bigEndian) { Array($0) })
        backing.append(contentsOf: [0x01, 0x02, 0x03, 0x04])

        let chunk = PWG1Packet.decodeAudioChunk(backing[1..<backing.endIndex])
        XCTAssertNotNil(chunk)
        XCTAssertEqual(chunk?.sampleRate, 48000)
        XCTAssertEqual(chunk?.channels, 2)
        XCTAssertEqual(chunk?.pcm, Data([0x01, 0x02, 0x03, 0x04]))
    }
}
