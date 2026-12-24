import SwiftUI

enum CropGuide: String, CaseIterable, Identifiable {
    case none = "Нет", scope = "2.39:1", flat = "1.85:1", square = "1:1", portrait = "4:5", vertical = "9:16"

    var id: String { rawValue }

    var aspect: Double? {
        switch self {
        case .none: return nil
        case .scope: return 2.39
        case .flat: return 1.85
        case .square: return 1
        case .portrait: return 4.0 / 5
        case .vertical: return 9.0 / 16
        }
    }
}

/// Thirds, crop and safe areas over the picture. Only on the phone: the render is not affected.
struct FrameGuides: View {
    let grid: Bool
    let safe: Bool
    let crop: CropGuide

    var body: some View {
        Canvas { context, size in
            let full = CGRect(origin: .zero, size: size)
            var frame = full
            if let aspect = crop.aspect {
                let width = min(size.width, size.height * aspect)
                let height = width / aspect
                frame = CGRect(x: (size.width - width) / 2, y: (size.height - height) / 2, width: width, height: height)
                var outside = Path(full)
                outside.addRect(frame)
                context.fill(outside, with: .color(.black.opacity(0.7)), style: FillStyle(eoFill: true))
            }
            if grid {
                var lines = Path()
                for i in 1...2 {
                    let x = frame.minX + frame.width * Double(i) / 3, y = frame.minY + frame.height * Double(i) / 3
                    lines.move(to: CGPoint(x: x, y: frame.minY))
                    lines.addLine(to: CGPoint(x: x, y: frame.maxY))
                    lines.move(to: CGPoint(x: frame.minX, y: y))
                    lines.addLine(to: CGPoint(x: frame.maxX, y: y))
                }
                context.stroke(lines, with: .color(.white.opacity(0.4)), lineWidth: 0.5)
            }
            if safe {
                for part in [0.9, 0.8] {
                    let area = frame.insetBy(dx: frame.width * (1 - part) / 2, dy: frame.height * (1 - part) / 2)
                    context.stroke(Path(area), with: .color(.white.opacity(0.6)), lineWidth: 0.5)
                }
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}
