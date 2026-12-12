import SwiftUI

struct GameDetailSheet: View {
    @EnvironmentObject private var library: GameLibraryStore
    @Environment(\.dismiss) private var dismiss

    @State private var draft: GameEntry
    let onPlay: (GameEntry) -> Void

    init(game: GameEntry, onPlay: @escaping (GameEntry) -> Void) {
        _draft = State(initialValue: game)
        self.onPlay = onPlay
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Game Identity") {
                    TextField("Title", text: $draft.title)
                    TextField("Executable Path", text: $draft.exeRelativePath)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Picker("Engine", selection: $draft.engineType) {
                        ForEach(GameEngineType.allCases, id: \.self) { type in
                            Text(type.rawValue).tag(type)
                        }
                    }
                }

                Section("Unity & Graphics") {
                    Picker("Renderer", selection: $draft.rendererPreset) {
                        ForEach(UnityRendererPreset.allCases) { preset in
                            Text(preset.rawValue).tag(preset)
                        }
                    }
                    Picker("Virtual Resolution", selection: $draft.resolution) {
                        ForEach(VirtualResolution.allCases) { res in
                            Text(res.rawValue).tag(res)
                        }
                    }
                }

                Section("Custom CLI Arguments (-run / Flags)") {
                    TextField("e.g. -popupwindow -logFile Z:\\_logs\\unity.log", text: $draft.customArgs)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                    Text("Effective: \(draft.effectiveLaunchArguments())")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Section("Guest VM Options") {
                    Stepper("RAM: \(draft.memoryMB) MB", value: $draft.memoryMB, in: 1024...4096, step: 512)
                    Toggle("Auto Shutdown VM on Exit", isOn: $draft.autoShutdown)
                    Toggle("Drop to cmd.exe on Exit (Debug)", isOn: $draft.debugShell)
                }
            }
            .navigationTitle(draft.title)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItemGroup(placement: .confirmationAction) {
                    Button("Save") {
                        library.updateGame(draft)
                        dismiss()
                    }
                    Button("Save & Play") {
                        library.updateGame(draft)
                        onPlay(draft)
                    }
                    .fontWeight(.semibold)
                }
            }
        }
    }
}
