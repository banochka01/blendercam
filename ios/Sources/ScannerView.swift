import AVFoundation
import SwiftUI

/// Full-screen QR reader. Reports the first BlenderCam code it sees.
struct ScannerView: View {
    let onFound: (URL) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var denied = false

    var body: some View {
        ZStack {
            Color.black
            if denied {
                Text("Нет доступа к камере. Включи его в Настройках iOS или введи адрес вручную.")
                    .multilineTextAlignment(.center)
                    .padding(40)
            } else {
                ScannerPreview(onFound: onFound)
            }
        }
        .ignoresSafeArea()
        .overlay(alignment: .topTrailing) {
            Button("Отмена") { dismiss() }
                .buttonStyle(.bordered)
                .padding()
        }
        .overlay(alignment: .bottom) {
            if !denied {
                Text("QR-код в Blender: вкладка BlenderCam, кнопка «Включить»")
                    .font(.footnote)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(.black.opacity(0.75), in: RoundedRectangle(cornerRadius: 8))
                    .padding()
            }
        }
        .task { denied = await !AVCaptureDevice.requestAccess(for: .video) }
    }
}

private struct ScannerPreview: UIViewRepresentable {
    let onFound: (URL) -> Void

    func makeUIView(context: Context) -> ScannerUIView { ScannerUIView(onFound: onFound) }
    func updateUIView(_ view: ScannerUIView, context: Context) {}
    static func dismantleUIView(_ view: ScannerUIView, coordinator: ()) { view.stop() }
}

private final class ScannerUIView: UIView, AVCaptureMetadataOutputObjectsDelegate {
    override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }

    private let session = AVCaptureSession()
    private let queue = DispatchQueue(label: "scanner")
    private let onFound: (URL) -> Void
    private var found = false

    init(onFound: @escaping (URL) -> Void) {
        self.onFound = onFound
        super.init(frame: .zero)
        let preview = layer as! AVCaptureVideoPreviewLayer
        preview.session = session
        preview.videoGravity = .resizeAspectFill
        queue.async { [self] in
            guard let device = AVCaptureDevice.default(for: .video),
                  let input = try? AVCaptureDeviceInput(device: device), session.canAddInput(input) else { return }
            session.addInput(input)
            let output = AVCaptureMetadataOutput()
            guard session.canAddOutput(output) else { return }
            session.addOutput(output)
            output.setMetadataObjectsDelegate(self, queue: .main)
            if output.availableMetadataObjectTypes.contains(.qr) { output.metadataObjectTypes = [.qr] }
            session.startRunning()
        }
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    func stop() {
        queue.async { [session] in session.stopRunning() }
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        let connection = (layer as? AVCaptureVideoPreviewLayer)?.connection
        if connection?.isVideoOrientationSupported == true {
            connection?.videoOrientation = window?.windowScene?.interfaceOrientation == .landscapeLeft
                ? .landscapeLeft : .landscapeRight
        }
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput, didOutput objects: [AVMetadataObject],
                        from connection: AVCaptureConnection) {
        guard !found else { return }
        for case let code as AVMetadataMachineReadableCodeObject in objects {
            if let text = code.stringValue, let url = URL(string: text), url.scheme == "blendercam" {
                found = true
                onFound(url)
                return
            }
        }
    }
}
