import SwiftUI

struct LiveView: View {
    private enum Dial { case lens, focus }

    @EnvironmentObject private var model: CameraModel
    @State private var dial = Dial.lens
    @State private var showsSettings = UserDefaults.standard.bool(forKey: "showSettings")
    @State private var tapPoint: CGPoint?

    var body: some View {
        HStack(spacing: 12) {
            VStack(spacing: 20) {
                RailButton("Настройки", icon: "slider.horizontal.3") { showsSettings = true }
                RailButton("В начало", icon: "arrow.counterclockwise") { model.goHome() }
                    .disabled(model.state.rec)
            }
            VStack(spacing: 8) {
                status
                viewfinder
                dialRow
            }
            VStack(spacing: 20) {
                RailButton(model.state.hold ? "Вести" : "Пауза",
                           icon: model.state.hold ? "move.3d" : "pause",
                           active: model.state.hold) { model.toggleHold() }
                RecordButton(recording: model.state.rec) { model.toggleRecording() }
                RailButton(model.state.playing ? "Стоп" : "Просмотр",
                           icon: model.state.playing ? "stop" : "play") { model.togglePlay() }
                    .disabled(model.state.rec)
            }
        }
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.black)
        .sheet(isPresented: $showsSettings) { SettingsView() }
    }

    // MARK: Status

    private var status: some View {
        HStack(spacing: 12) {
            if model.state.rec {
                Label(timecode, systemImage: "circle.fill").foregroundStyle(.red)
            } else {
                Text(timecode)
            }
            Text(model.state.camera ?? "Нет камеры").foregroundStyle(.secondary).lineLimit(1)
            Spacer()
            if let warning {
                Label(warning, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.accent).lineLimit(1)
            }
        }
        .font(.footnote.monospacedDigit())
        .frame(height: 20)
    }

    private var timecode: String {
        let fps = max(1, Int(model.state.fps.rounded()))
        let frame = max(0, model.state.frame)
        let seconds = frame / fps
        return String(format: "%02d:%02d:%02d", seconds / 60, seconds % 60, frame % fps)
    }

    private var warning: String? {
        if model.isReconnecting { return "Нет связи, переподключаюсь" }
        switch model.tracking {
        case .normal: return nil
        case .starting: return "Поводи телефоном по сторонам"
        case .tooDark: return "Слишком темно"
        case .tooFast: return "Слишком быстро"
        case .noDetail: return "Наведи на что-нибудь с деталями"
        case .denied: return "Нет доступа к камере. Включи его в Настройках iOS"
        case .unsupported: return "Отслеживание недоступно"
        }
    }

    // MARK: Viewfinder

    private var viewfinder: some View {
        ZStack {
            if let image = model.image {
                Image(uiImage: image)
                    .resizable()
                    .overlay { tapArea }
                    .aspectRatio(image.size, contentMode: .fit)
                    .accessibilityLabel("Вид из камеры Blender")
            } else {
                Text(model.state.video ? "Жду картинку из Blender" : "Картинка выключена или в Blender не открыт 3D-вид")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .overlay(alignment: .bottom) {
            if let toast = model.toast {
                Text(toast)
                    .font(.footnote)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(.black.opacity(0.75), in: RoundedRectangle(cornerRadius: 8))
                    .padding(8)
                    .transition(.opacity)
            }
        }
        .animation(.easeOut(duration: 0.2), value: model.toast)
    }

    private var tapArea: some View {
        GeometryReader { box in
            Color.clear
                .contentShape(Rectangle())
                .onTapGesture { point in
                    model.focus(atX: point.x / box.size.width, y: point.y / box.size.height)
                    dial = .focus
                    tapPoint = point
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
                        if tapPoint == point { tapPoint = nil }
                    }
                }
            if let tapPoint {
                RoundedRectangle(cornerRadius: 4)
                    .stroke(.accent, lineWidth: 1.5)
                    .frame(width: 56, height: 56)
                    .position(tapPoint)
                    .allowsHitTesting(false)
            }
        }
        .clipped()
    }

    // MARK: Lens and focus

    private var dialRow: some View {
        HStack(spacing: 12) {
            Picker("Регулятор", selection: $dial) {
                Text("Объектив").tag(Dial.lens)
                Text("Фокус").tag(Dial.focus)
            }
            .pickerStyle(.segmented)
            .frame(width: 180)
            switch dial {
            case .lens:
                LogSlider(title: "Фокусное расстояние", value: model.binding("lens", \.lens), range: 10...300)
                Text("\(Int(model.state.lens.rounded())) мм").dialValue()
            case .focus:
                LogSlider(title: "Дистанция фокуса", value: Binding(
                    get: { model.state.focus },
                    set: { value in
                        if !model.state.dof { model.set("dof", \.dof, true) }
                        model.set("focus", \.focus, value)
                    }), range: 0.1...1000)
                    .disabled(model.state.focusObject != nil)
                Text(model.state.focusObject ?? String(format: model.state.focus < 10 ? "%.2f м" : "%.1f м", model.state.focus))
                    .dialValue()
            }
        }
        .frame(height: 36)
        .disabled(model.state.camera == nil)
    }
}

private extension Text {
    func dialValue() -> some View {
        font(.callout.monospacedDigit()).lineLimit(1).frame(width: 72, alignment: .trailing)
    }
}

/// Lens and distance feel even when each step multiplies the value.
struct LogSlider: View {
    let title: String
    @Binding var value: Double
    let range: ClosedRange<Double>

    var body: some View {
        Slider(value: Binding(
            get: { log(min(max(value, range.lowerBound), range.upperBound)) },
            set: { value = exp($0) }
        ), in: log(range.lowerBound)...log(range.upperBound)) {
            Text(title)
        }
    }
}

private struct RailButton: View {
    let title: String
    let icon: String
    let active: Bool
    let action: () -> Void
    @Environment(\.isEnabled) private var isEnabled

    init(_ title: String, icon: String, active: Bool = false, action: @escaping () -> Void) {
        self.title = title
        self.icon = icon
        self.active = active
        self.action = action
    }

    var body: some View {
        Button(action: action) {
            VStack(spacing: 4) {
                Image(systemName: icon).font(.title3).frame(height: 24)
                Text(title).font(.caption2).lineLimit(1)
            }
            .frame(width: 72, height: 56)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .foregroundStyle(active ? .accent : .white)
        .opacity(isEnabled ? 1 : 0.35)
    }
}

private struct RecordButton: View {
    let recording: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            ZStack {
                Circle().stroke(.white, lineWidth: 3)
                RoundedRectangle(cornerRadius: recording ? 6 : 27)
                    .fill(.red)
                    .frame(width: recording ? 28 : 54, height: recording ? 28 : 54)
            }
            .frame(width: 66, height: 66)
        }
        .buttonStyle(.plain)
        .animation(.easeOut(duration: 0.15), value: recording)
        .accessibilityLabel(recording ? "Остановить запись" : "Начать запись")
    }
}
