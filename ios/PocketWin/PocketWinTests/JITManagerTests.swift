import XCTest
@testable import PocketWin

final class JITManagerTests: XCTestCase {
    func testBuildsValidStikJITURL() {
        let url = JITManager.buildStikDebugURL(bundleIdentifier: "com.pocketwin.app")
        XCTAssertEqual(url?.absoluteString, "stikjit://enable-jit?bundle-id=com.pocketwin.app")
    }

    func testRejectsEmptyBundleIdentifier() {
        XCTAssertNil(JITManager.buildStikDebugURL(bundleIdentifier: nil))
        XCTAssertNil(JITManager.buildStikDebugURL(bundleIdentifier: ""))
    }

    func testPercentEncodesBundleIdentifier() {
        let url = JITManager.buildStikDebugURL(bundleIdentifier: "com.pocketwin.app beta")
        XCTAssertEqual(url?.absoluteString, "stikjit://enable-jit?bundle-id=com.pocketwin.app%20beta")
    }

    func testEntitlementSummaryContainsFields() {
        let summary = EntitlementProbe.summary()
        XCTAssertTrue(summary.contains("cs_flags=0x"))
        XCTAssertTrue(summary.contains("debugged="))
    }
}
