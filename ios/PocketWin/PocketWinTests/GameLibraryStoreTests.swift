import XCTest
@testable import PocketWin

@MainActor
final class GameLibraryStoreTests: XCTestCase {
    private var tempRoot: URL!

    override func setUp() {
        super.setUp()
        tempRoot = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try? FileManager.default.createDirectory(at: tempRoot, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: tempRoot)
        super.tearDown()
    }

    func testDetectsUnityExecutableOverCrashHandler() throws {
        let gameDir = tempRoot.appendingPathComponent("Games/SampleUnity", isDirectory: true)
        let dataDir = gameDir.appendingPathComponent("Sample_Data", isDirectory: true)
        try FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: gameDir.appendingPathComponent("UnityCrashHandler64.exe").path, contents: Data())
        FileManager.default.createFile(atPath: gameDir.appendingPathComponent("UnityPlayer.dll").path, contents: Data())
        FileManager.default.createFile(atPath: gameDir.appendingPathComponent("Sample.exe").path, contents: Data())

        let discovered = GameLibraryStore.detectPrimaryExecutable(in: gameDir)
        XCTAssertEqual(discovered?.exeRelativePath, "Sample.exe")
        XCTAssertEqual(discovered?.engineType, .unity)
    }

    func testRescansDroppedFoldersAndPersistsLibrary() throws {
        let store = GameLibraryStore(rootDirectory: tempRoot)
        let droppedDir = store.gamesDirectory.appendingPathComponent("IndieQuest", isDirectory: true)
        try FileManager.default.createDirectory(at: droppedDir, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: droppedDir.appendingPathComponent("game.exe").path, contents: Data())

        store.rescanDroppedFolders()
        XCTAssertEqual(store.games.count, 1)
        XCTAssertEqual(store.games.first?.title, "IndieQuest")
        XCTAssertEqual(store.games.first?.exeRelativePath, "game.exe")

        let reloaded = GameLibraryStore(rootDirectory: tempRoot)
        XCTAssertEqual(reloaded.games.count, 1)
        XCTAssertEqual(reloaded.games.first?.folderName, "IndieQuest")
    }

    func testEffectiveLaunchArgumentsIncludesUnityFlags() {
        let entry = GameEntry(
            title: "MyUnity",
            folderName: "MyUnity",
            exeRelativePath: "MyUnity.exe",
            engineType: .unity,
            rendererPreset: .d3d11,
            resolution: .hd720,
            customArgs: "-popupwindow"
        )
        XCTAssertEqual(
            entry.effectiveLaunchArguments(),
            "-screen-fullscreen 1 -screen-width 1280 -screen-height 720 -force-d3d11 -popupwindow"
        )
    }
}
