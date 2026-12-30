import SwiftUI

struct MatchView: View {
    @EnvironmentObject private var app: AppModel
    @Environment(\.dismiss) private var dismiss

    let game: CatalogGame

    @SwiftUI.State private var f95URL: String
    @SwiftUI.State private var lewdcornerURL: String
    @SwiftUI.State private var titleOverride: String
    @SwiftUI.State private var developerOverride: String
    @SwiftUI.State private var saving = false
    @SwiftUI.State private var errorMessage: String?

    private let metadata: GameMetadata?

    init(game: CatalogGame, metadata: GameMetadata?) {
        self.game = game
        self.metadata = metadata
        _f95URL = SwiftUI.State(initialValue: metadata?.f95?.url ?? "")
        _lewdcornerURL = SwiftUI.State(initialValue: metadata?.lewdcorner?.url ?? "")
        _titleOverride = SwiftUI.State(initialValue: "")
        _developerOverride = SwiftUI.State(initialValue: "")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://f95zone.to/threads/…", text: $f95URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    if let alternatives = metadata?.f95?.alternatives, !alternatives.isEmpty {
                        DisclosureGroup("Close title matches") {
                            ForEach(alternatives) { alternative in
                                alternativeRow(alternative, host: "f95zone.to") {
                                    f95URL = alternative.url
                                }
                            }
                        }
                    }
                } header: {
                    Text("F95 thread")
                } footer: {
                    Text("F95 supplies the primary description, developer, version and tags. It needs a sign-in on the PC bridge first.")
                }

                Section {
                    TextField("https://lewdcorner.com/threads/…", text: $lewdcornerURL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    if let alternatives = metadata?.lewdcorner?.alternatives, !alternatives.isEmpty {
                        DisclosureGroup("Close title matches") {
                            ForEach(alternatives) { alternative in
                                alternativeRow(alternative, host: "lewdcorner.com") {
                                    lewdcornerURL = alternative.url
                                }
                            }
                        }
                    }
                } header: {
                    Text("LewdCorner thread")
                } footer: {
                    Text("LewdCorner needs no sign-in and acts as the image and text fallback. Images are taken from here first when it is matched.")
                }

                Section {
                    TextField("Optional title for automatic search", text: $titleOverride)
                        .autocorrectionDisabled()
                    TextField("Optional developer name to combine with the title", text: $developerOverride)
                        .autocorrectionDisabled()
                } header: {
                    Text("Search help")
                } footer: {
                    Text("Use a shorter or cleaner title when the game folder name differs from the forum thread. A developer name can be added to narrow automatic matching.")
                }

                if let errorMessage {
                    Section {
                        Label(errorMessage, systemImage: "exclamationmark.triangle.fill")
                            .font(.footnote)
                            .foregroundStyle(.orange)
                    }
                }

                Section {
                    Button(role: .destructive) {
                        f95URL = ""
                        lewdcornerURL = ""
                        titleOverride = ""
                        developerOverride = ""
                        errorMessage = nil
                    } label: {
                        Text("Clear all overrides")
                    }
                    .disabled(saving || !hasAnyOverride)
                } footer: {
                    Text("Saving with every field empty returns this game to automatic matching. Links are checked against the two supported forums before saving.")
                }
            }
            .navigationTitle("Change match")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                        .disabled(saving)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button {
                        save()
                    } label: {
                        if saving {
                            ProgressView().controlSize(.small)
                        } else {
                            Text("Save")
                        }
                    }
                    .disabled(saving || !anythingEntered)
                }
            }
            .interactiveDismissDisabled(saving)
        }
        .preferredColorScheme(.dark)
        .tint(.pwAccent)
    }

    private var hasAnyOverride: Bool {
        !f95URL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !lewdcornerURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !titleOverride.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !developerOverride.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Saving must always be possible after clearing too, so the Save button
    /// is only disabled when nothing was ever matched and every field is empty.
    private var anythingEntered: Bool {
        hasAnyOverride || metadata?.f95?.matched == true || metadata?.lewdcorner?.matched == true
    }

    private func alternativeRow(_ alternative: SourceAlternative, host: String, choose: @escaping () -> Void) -> some View {
        Button(action: choose) {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(alternative.title)
                        .font(.subheadline)
                        .foregroundStyle(.primary)
                        .multilineTextAlignment(.leading)
                    Text(alternative.url.replacingOccurrences(of: "https://", with: ""))
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                Image(systemName: "arrow.up.left")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(Color.pwTeal)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Use \(alternative.title) from \(host)")
    }

    private func save() {
        errorMessage = nil
        saving = true
        let request = MatchOverrideRequest(
            f95Url: f95URL.trimmingCharacters(in: .whitespacesAndNewlines),
            lewdcornerUrl: lewdcornerURL.trimmingCharacters(in: .whitespacesAndNewlines),
            title: titleOverride.trimmingCharacters(in: .whitespacesAndNewlines),
            developer: developerOverride.trimmingCharacters(in: .whitespacesAndNewlines)
        )
        Task {
            do {
                _ = try await app.setMatch(for: game.id, request: request)
                saving = false
                dismiss()
            } catch {
                saving = false
                errorMessage = AppModel.describe(error)
            }
        }
    }
}
