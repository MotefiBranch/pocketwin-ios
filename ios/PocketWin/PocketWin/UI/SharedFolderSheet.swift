import SwiftUI

struct SharedFolderSheet: View {
    @Environment(\.dismiss) private var dismiss

    let sharedURL: URL
    let port: UInt16
    let isRunning: Bool

    @State private var items: [String] = []

    var body: some View {
        NavigationStack {
            List {
                Section("Guest Bridge Status") {
                    LabeledContent("WebDAV Server", value: isRunning ? "Listening (10.0.2.2:\(port))" : "Stopped")
                    LabeledContent("Windows Mount", value: "Z:\\")
                    Text("Accessible on iPhone via Files > On My iPhone > PocketWin > Shared")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Section("Files in Shared Folder") {
                    if items.isEmpty {
                        Text("Folder is empty. Drop saves, mods, or configs here.")
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(items, id: \.self) { name in
                            Label(name, systemImage: "doc")
                        }
                    }
                }
            }
            .navigationTitle("Shared Folder (Z:\\)")
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .onAppear(perform: reloadFiles)
        }
    }

    private func reloadFiles() {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: sharedURL.path)) ?? []
        items = names.sorted()
    }
}
