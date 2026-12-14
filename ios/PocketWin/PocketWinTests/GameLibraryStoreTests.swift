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

    func testPreflightRequiresJITAndBaseImage() {
        XCTAssertEqual(VMPreflight.evaluate(jitActive: true, hasBaseImage: true), .ready)
        XCTAssertEqual(VMPreflight.evaluate(jitActive: false, hasBaseImage: true), .blockedJIT)
        XCTAssertEqual(VMPreflight.evaluate(jitActive: true, hasBaseImage: false), .blockedBaseImage)
        XCTAssertEqual(VMPreflight.evaluate(jitActive: false, hasBaseImage: false), .blockedBaseImage)
    }

    func testPendingLaunchRoundTrip() {
        let id = UUID()
        PendingLaunch.set(id)
        XCTAssertEqual(PendingLaunch.peek(), id)
        XCTAssertEqual(PendingLaunch.take(), id)
        XCTAssertNil(PendingLaunch.peek())
    }

    func testQEMUArgsIncludeHeadlessDisplayAndCPUModel() {
        let cfg = VMConfiguration(
            baseImageURL: URL(fileURLWithPath: "/tmp/base.qcow2"),
            memoryMB: 1536,
            resolution: .qhd540,
            jitActive: true,
            sharedPort: 8080
        )
        let args = QEMUCommandLineBuilder.buildArguments(for: cfg)

        func value(after flag: String) -> String? {
            guard let index = args.firstIndex(of: flag), index + 1 < args.count else { return nil }
            return args[index + 1]
        }

        XCTAssertTrue(args.contains("-display"), "must not try to open a host UI on iOS")
        XCTAssertEqual(value(after: "-display"), "none")
        XCTAssertEqual(value(after: "-cpu"), "max")
        XCTAssertEqual(value(after: "-m"), "1536M")
        // resolution globals must be emitted for every preset, not only hd900
        XCTAssertTrue(args.contains("qxl-vga.xres=960"))
        XCTAssertTrue(args.contains("qxl-vga.yres=540"))
        // storage must be writeback-cached AHCI/IDE
        XCTAssertTrue(args.joined(separator: " ").contains("cache=writeback"))
        XCTAssertTrue(args.joined(separator: " ").contains("-accel"))
    }

    func testQEMUArgsAreSingleThreadedWithoutJIT() {
        let cfg = VMConfiguration(
            baseImageURL: URL(fileURLWithPath: "/tmp/base.qcow2"),
            memoryMB: 1024,
            resolution: .qhd540,
            jitActive: false,
            sharedPort: 8080
        )
        let args = QEMUCommandLineBuilder.buildArguments(for: cfg)
        XCTAssertTrue(args.joined(separator: " ").contains("tcg,thread=single"))
    }

    func testMemoryBudgetReservesOverheadUnderJetsamLimit() {
        // Guest RAM = available − 768 MB reserve (tb 128 + QEMU/Metal ~360 +
        // headroom), floored to 256 and capped at maxGuestMB (1536); jetsam
        // kills the app at ~2.35 GB footprint on a 4 GB device.
        XCTAssertEqual(MemoryBudget.clamp(requestedMB: 4096, availableBytes: 3_000 * 1024 * 1024), 1536)
        XCTAssertEqual(MemoryBudget.clamp(requestedMB: 2048, availableBytes: 8_000 * 1024 * 1024), 1536)
        XCTAssertEqual(MemoryBudget.clamp(requestedMB: 2048, availableBytes: 2_400 * 1024 * 1024), 1536)
        XCTAssertEqual(MemoryBudget.clamp(requestedMB: 2048, availableBytes: 2_200 * 1024 * 1024), 1280)
        XCTAssertEqual(MemoryBudget.clamp(requestedMB: 1024, availableBytes: 8_000 * 1024 * 1024), 1024)
        XCTAssertEqual(MemoryBudget.clamp(requestedMB: 1024, availableBytes: 400 * 1024 * 1024), 512)
    }
}
