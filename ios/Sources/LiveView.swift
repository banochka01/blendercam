import SwiftUI

struct LiveView: View {
    private enum Dial { case lens, focus, move, smooth }

    @EnvironmentObject private var model: CameraModel
    @State private var dial = Self.testDial ? Dial.move : .lens
    @State private var showsSettings = UserDefaults.standard.bool(forKey: "showSettings")
    @State private var showsTakes = UserDefaults.standard.bool(forKey: "showTakes")
    @State private var tapPoint: CGPoint?
    @AppStorage("grid") private var grid = false
    @AppStorage("safe") private var safe = false
    @AppStorage("crop") private var crop = CropGuide.none
    @AppStorage("sticks") private var sticks = true

    /// Lets the simulator test open the movement dial.
    private static let testDial = UserDefaults.standard.bool(forKey: "showMove")

    var body: some View {
        HStack(spacing: 12) {
            VStack(spacing: 10) {
                RailButton("Настройки", icon: "slider.horizontal.3") { showsSettings = true }
                RailButton("Дубли", icon: "film.stack") { showsTakes = true }
                    .disabled(model.state.rec)
                RailButton("Фонарик", icon: model.state.torch ? "flashlight.on.fill" : "flashlight.off.fill",
                           active: model.state.torch) { model.set("torch", \.torch, !model.state.torch) }
                    .disabled(model.state.camera == nil)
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
                RecordButton(recording: model.state.rec || model.countdown != nil) { model.toggleRecording() }
                RailButton(model.state.playing ? "Стоп" : "Просмотр",
                           icon: model.state.playing ? "stop" : "play") { model.togglePlay() }
                    .disabled(model.state.rec)
            }
        }
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.black)
        .sheet(isPresented: $showsSettings) { SettingsView() }
        .sheet(isPresented: $showsTakes) { TakesView() }
        .onChange(of: model.state.rec) { if $0, dial == .smooth { dial = .lens } }
        .onChange(of: model.activeTake?.id) { id in
            if Self.testDial { return }
            if id != nil { dial = .smooth } else if dial == .smooth { dial = .lens }
        }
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
            if dial == .move {
                Text("Телефон сдвинут на \(String(format: "%.2f", model.moved)) м").foregroundStyle(.secondary).lineLimit(1)
            }
            if let progress = model.uploadProgress {
                Text("Видео \(Int(progress * 100)) %").foregroundStyle(.secondary)
            }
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
        case .normal: return stuck
        case .starting: return "Поводи телефоном по сторонам"
        case .tooDark: return "Слишком темно"
        case .tooFast: return "Слишком быстро"
        case .noDetail: return "Вижу только поворот, наведи на что-нибудь с деталями"
        case .denied: return "Нет доступа к камере. Включи его в Настройках iOS"
        case .unsupported: return "Отслеживание недоступно"
        }
    }

    /// Reasons why walking does not show in the picture although tracking is fine.
    private var stuck: String? {
        let state = model.state
        if state.camera == nil || state.hold { return nil }
        if state.ortho { return "Камера без перспективы: шаг вперёд не виден" }
        let locked = [(state.lockX, "X"), (state.lockY, "Y"), (state.lockZ, "Z")].filter { $0.0 }.map { $0.1 }
        return locked.isEmpty ? nil : "Не двигается по " + locked.joined(separator: ", ")
    }

    // MARK: Viewfinder

    private var viewfinder: some View {
        ZStack {
            if let size = model.videoSize {
                picture(SurfaceView(surface: model.surface), size: size)
            } else if let image = model.image {
                picture(Image(uiImage: image).resizable(), size: image.size)
            } else {
                Text(model.state.video ? "Жду картинку из Blender" : "Картинка выключена или в Blender не открыт 3D-вид")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .overlay {
            if let countdown = model.countdown {
                Text("\(countdown)")
                    .font(.system(size: 120, weight: .semibold).monospacedDigit())
                    .shadow(color: .black.opacity(0.6), radius: 8)
                    .allowsHitTesting(false)
            }
        }
        .overlay(alignment: .bottomLeading) {
            if showsSticks {
                StickView(title: "Полёт") { model.fly(right: $0, forward: $1) }.padding(8)
            }
        }
        .overlay(alignment: .bottomTrailing) {
            if showsSticks {
                StickView(title: "Высота", axes: .vertical) { model.fly(up: $1) }.padding(8)
            }
        }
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

    private var showsTakeDial: Bool { model.activeTake != nil && !model.state.rec }

    private var showsSticks: Bool { sticks && !model.state.hold && model.state.camera != nil }

    private func picture(_ content: some View, size: CGSize) -> some View {
        content
            .overlay { FrameGuides(grid: grid, safe: safe, crop: crop) }
            .overlay { tapArea }
            .aspectRatio(size, contentMode: .fit)
            .accessibilityLabel("Вид из камеры Blender")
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
                Text("Ход").tag(Dial.move)
                if showsTakeDial { Text("Дубль").tag(Dial.smooth) }
            }
            .pickerStyle(.segmented)
            .frame(width: showsTakeDial ? 280 : 210)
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
                focusMark(0, "A")
                focusMark(1, "B")
                Text(model.state.focusObject ?? String(format: model.state.focus < 10 ? "%.2f м" : "%.1f м", model.state.focus))
                    .dialValue()
            case .move:
                LogSlider(title: "Ход камеры", value: model.binding("scale", \.scale), range: 0.1...100)
                Text(String(format: model.state.scale < 10 ? "%.1f×" : "%.0f×", model.state.scale)).dialValue()
            case .smooth:
                Slider(value: Binding(get: { model.activeTake?.smooth ?? 0 }, set: { model.setTakeSmooth($0) }),
                       in: 0...1) { Text("Сглаживание дубля") }
                    .disabled(model.state.rec)
                Text("\(Int(((model.activeTake?.smooth ?? 0) * 100).rounded())) %").dialValue()
            }
        }
        .frame(height: 36)
        .disabled(model.state.camera == nil)
    }
}

private extension LiveView {
    /// The first tap remembers the current distance, later taps pull focus to it.
    @ViewBuilder func focusMark(_ index: Int, _ name: String) -> some View {
        let mark = model.focusMarks[index]
        Menu {
            Button("Запомнить \(String(format: "%.2f м", model.state.focus))") {
                model.focusMarks[index] = model.state.focus
            }
            if mark != nil {
                Button("Стереть", role: .destructive) { model.focusMarks[index] = nil }
            }
        } label: {
            Text(name)
                .font(.callout.weight(.semibold))
                .foregroundStyle(mark == nil ? .white : .black)
                .frame(width: 32, height: 32)
                .background { Circle().fill(mark == nil ? Color.white.opacity(0.15) : .accent) }
                .frame(width: 36, height: 44)
                .contentShape(Rectangle())
        } primaryAction: {
            if let mark { model.pullFocus(to: mark) } else { model.focusMarks[index] = model.state.focus }
        }
        .disabled(model.state.focusObject != nil)
        .accessibilityLabel(mark == nil ? "Запомнить фокус \(name)" : "Перевести фокус на \(name)")
    }
}

private struct SurfaceView: UIViewRepresentable {
    let surface: VideoSurface

    func makeUIView(context: Context) -> VideoSurface.View { surface.view }
    func updateUIView(_ view: VideoSurface.View, context: Context) {}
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
