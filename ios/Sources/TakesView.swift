import SwiftUI

struct TakesView: View {
    @EnvironmentObject private var model: CameraModel
    @Environment(\.dismiss) private var dismiss
    @State private var deleting: Take?

    var body: some View {
        NavigationStack {
            List(model.state.takes.reversed()) { take in
                Button {
                    model.use(take)
                    dismiss()
                } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(take.name)
                            Text(details(take)).font(.footnote).foregroundStyle(.secondary)
                        }
                        Spacer()
                        if take.active {
                            Image(systemName: "checkmark").foregroundStyle(.accent).accessibilityLabel("Выбран")
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .swipeActions {
                    Button("Удалить") { deleting = take }.tint(.red)
                }
            }
            .overlay {
                if model.state.takes.isEmpty {
                    Text("Здесь появятся записанные дубли").foregroundStyle(.secondary)
                }
            }
            .navigationTitle("Дубли")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Готово") { dismiss() }
                }
            }
            .alert("Удалить \(deleting?.name ?? "")?", isPresented: Binding(
                get: { deleting != nil }, set: { if !$0 { deleting = nil } }), presenting: deleting) { take in
                Button("Удалить", role: .destructive) { model.delete(take) }
                Button("Отмена", role: .cancel) {}
            } message: { _ in
                Text("Дубль исчезнет из файла Blender.")
            }
        }
    }

    private func details(_ take: Take) -> String {
        String(format: "%.1f с", take.seconds) + (take.clip ? ", с видео" : "")
    }
}
