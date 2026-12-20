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
}
