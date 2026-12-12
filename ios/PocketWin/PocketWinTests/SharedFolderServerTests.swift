import XCTest
@testable import PocketWin

final class SharedFolderServerTests: XCTestCase {
    private var tempRoot: URL!
    private var sharedRoot: URL!
    private var gamesRoot: URL!

    override func setUp() {
        super.setUp()
        tempRoot = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        sharedRoot = tempRoot.appendingPathComponent("Shared", isDirectory: true)
        gamesRoot = tempRoot.appendingPathComponent("Games", isDirectory: true)
        try? FileManager.default.createDirectory(at: sharedRoot, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: gamesRoot, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: tempRoot)
        super.tearDown()
    }

    func testPutGetAndPropfindRoundTrip() {
        let handler = WebDAVHandler(sharedRoot: sharedRoot, gamesRoot: gamesRoot)
        let putResp = handler.handleRequest(
            method: "PUT",
            path: "/DavWWWRoot/save.dat",
            headers: [:],
            body: Data("SAVE_PAYLOAD".utf8)
        )
        XCTAssertEqual(putResp.statusCode, 201)

        let getResp = handler.handleRequest(method: "GET", path: "/save.dat", headers: [:], body: Data())
        XCTAssertEqual(getResp.statusCode, 200)
        XCTAssertEqual(String(data: getResp.body, encoding: .utf8), "SAVE_PAYLOAD")

        let propResp = handler.handleRequest(method: "PROPFIND", path: "/", headers: ["Depth": "1"], body: Data())
        XCTAssertEqual(propResp.statusCode, 207)
        let xml = String(data: propResp.body, encoding: .utf8) ?? ""
        XCTAssertTrue(xml.contains("save.dat"))
        XCTAssertTrue(xml.contains("/Games/"))
    }

    func testBlocksPathTraversal() {
        let handler = WebDAVHandler(sharedRoot: sharedRoot, gamesRoot: gamesRoot)
        let resp = handler.handleRequest(method: "GET", path: "/../System/secret", headers: [:], body: Data())
        XCTAssertEqual(resp.statusCode, 403)
    }
}
