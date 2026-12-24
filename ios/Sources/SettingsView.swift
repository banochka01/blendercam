import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var model: CameraModel
    @Environment(\.dismiss) private var dismiss
    @AppStorage("grid") private var grid = false
    @AppStorage("safe") private var safe = false
    @AppStorage("crop") private var crop = CropGuide.none
    @AppStorage("sticks") private var sticks = true

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    LabeledContent("Ход камеры") {
                        LogSlider(title: "Ход камеры", value: model.binding("scale", \.scale), range: 0.1...100)
                        Text(String(format: model.state.scale < 10 ? "%.1f×" : "%.0f×", model.state.scale))
                            .monospacedDigit().frame(width: 56, alignment: .trailing)
                    }
                    LabeledContent("Сглаживание") {
                        Slider(value: model.binding("smooth", \.smooth), in: 0...1) { Text("Сглаживание") }
                        Text("\(Int((model.state.smooth * 100).rounded())) %")
                            .monospacedDigit().frame(width: 56, alignment: .trailing)
                    }
                    Toggle("Джойстики", isOn: $sticks)
                    if sticks {
                        LabeledContent("Скорость полёта") {
                            LogSlider(title: "Скорость полёта", value: model.binding("flySpeed", \.flySpeed), range: 0.1...100)
                            Text(String(format: model.state.flySpeed < 10 ? "%.1f м/с" : "%.0f м/с", model.state.flySpeed))
                                .monospacedDigit().frame(width: 72, alignment: .trailing)
                        }
                    }
                } header: {
                    Text("Движение")
                } footer: {
                    Text("Ход 10× превращает один метр в комнате в десять метров сцены. Дубль записывается без сглаживания, его плавность можно выбрать потом.")
                }
                Section {
                    Picker("Отсчёт перед записью", selection: model.$countdownLength) {
                        Text("Нет").tag(0)
                        ForEach([3, 5, 10], id: \.self) { Text("\($0) с").tag($0) }
                    }
                    Toggle("Снимать видео на камеру телефона", isOn: model.$films)
                } header: {
                    Text("Запись")
                } footer: {
                    Text("Видео отправится в Blender и встанет фоном камеры, а её движение и объектив совпадут с ним. Для совпадения оставь ход 1× и не пользуйся блокировками и джойстиками.")
                }
                .disabled(model.state.rec)
                Section("Разметка кадра") {
                    Toggle("Сетка третей", isOn: $grid)
                    Toggle("Безопасные зоны", isOn: $safe)
                    Picker("Кадрирование", selection: $crop) {
                        ForEach(CropGuide.allCases) { Text($0.rawValue).tag($0) }
                    }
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
                Section {
                    Toggle("Фонарик", isOn: model.binding("torch", \.torch))
                    LabeledContent("Яркость") {
                        LogSlider(title: "Яркость фонарика", value: model.binding("torchPower", \.torchPower), range: 1...2000)
                        Text("\(Int(model.state.torchPower.rounded())) Вт")
                            .monospacedDigit().frame(width: 72, alignment: .trailing)
                    }
                } header: {
                    Text("Свет")
                } footer: {
                    Text("Светит в сцене Blender рядом с объективом. Включение и яркость записываются в дубль.")
                }
                Section("Фокус") {
                    Toggle("Глубина резкости", isOn: model.binding("dof", \.dof))
                        .disabled(model.state.camera == nil)
                    Stepper(value: model.$pullSeconds, in: 0.5...10, step: 0.5) {
                        LabeledContent("Перевод между A и B", value: String(format: "%.1f с", model.pullSeconds))
                    }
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
