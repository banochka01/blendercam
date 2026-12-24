import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var model: CameraModel
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LabeledContent("Масштаб") {
                        LogSlider(title: "Масштаб", value: model.binding("scale", \.scale), range: 0.1...100)
                        Text(String(format: model.state.scale < 10 ? "%.1f×" : "%.0f×", model.state.scale))
                            .monospacedDigit().frame(width: 56, alignment: .trailing)
                    }
                    LabeledContent("Сглаживание") {
                        Slider(value: model.binding("smooth", \.smooth), in: 0...1) { Text("Сглаживание") }
                        Text("\(Int((model.state.smooth * 100).rounded())) %")
                            .monospacedDigit().frame(width: 56, alignment: .trailing)
                    }
                } header: {
                    Text("Движение")
                } footer: {
                    Text("Масштаб 10× превращает один метр в комнате в десять метров сцены.")
                }
                Section("Не двигать по осям") {
                    Toggle("X", isOn: model.binding("lockX", \.lockX))
                    Toggle("Y", isOn: model.binding("lockY", \.lockY))
                    Toggle("Z, высота", isOn: model.binding("lockZ", \.lockZ))
                }
                Section("Вращение") {
                    Toggle("Держать горизонт", isOn: model.binding("level", \.level))
                    Toggle("Не поворачивать", isOn: model.binding("lockPan", \.lockPan))
                    Toggle("Не наклонять", isOn: model.binding("lockTilt", \.lockTilt))
                }
                Section("Фокус") {
                    Toggle("Глубина резкости", isOn: model.binding("dof", \.dof))
                        .disabled(model.state.camera == nil)
                }
                Section {
                    Button("Отключиться", role: .destructive) {
                        dismiss()
                        model.disconnect()
                    }
                }
            }
            .navigationTitle("Настройки")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Готово") { dismiss() }
                }
            }
        }
    }
}
