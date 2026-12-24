import SwiftUI

/// An on-screen thumb stick. Springs back when released, including when the system cancels the touch.
struct StickView: View {
    enum Axes { case both, vertical }

    let title: String
    var axes = Axes.both
    /// Both values are -1...1, right and up are positive.
    let onMove: (_ x: Double, _ y: Double) -> Void

    @GestureState private var offset = CGSize.zero
    private let radius = 40.0

    var body: some View {
        ZStack {
            Capsule()
                .fill(.black.opacity(0.35))
                .overlay { Capsule().stroke(.white.opacity(0.35), lineWidth: 1) }
            Circle()
                .fill(.white.opacity(offset == .zero ? 0.45 : 0.9))
                .frame(width: 36, height: 36)
                .offset(offset)
        }
        .frame(width: axes == .both ? radius * 2 + 8 : 44, height: radius * 2 + 8)
        .contentShape(Rectangle())
        .gesture(DragGesture(minimumDistance: 0).updating($offset) { drag, offset, _ in
            var x = axes == .both ? drag.translation.width : 0
            var y = drag.translation.height
            let length = hypot(x, y)
            if length > radius {
                x *= radius / length
                y *= radius / length
            }
            offset = CGSize(width: x, height: y)
        })
        .onChange(of: offset) { onMove(curve($0.width), -curve($0.height)) }
        .onDisappear { onMove(0, 0) }
        .accessibilityLabel(title)
    }

    /// Fine control near the centre, full speed at the edge.
    private func curve(_ value: Double) -> Double {
        let v = value / radius
        return v * abs(v)
    }
}
