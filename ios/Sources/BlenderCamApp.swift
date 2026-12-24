import SwiftUI

@main
struct BlenderCamApp: App {
    @StateObject private var model = CameraModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            Group {
                if model.isLive {
                    LiveView()
                } else {
                    ConnectView()
                }
            }
            .environmentObject(model)
            .tint(.accent)
            .preferredColorScheme(.dark)
            .statusBarHidden()
            .persistentSystemOverlays(.hidden)
            .onOpenURL { model.fill(from: $0) }
            .onChange(of: scenePhase) { model.scenePhaseChanged($0) }
        }
    }
}

extension ShapeStyle where Self == Color {
    static var accent: Color { Color(red: 0.95, green: 0.55, blue: 0.16) }
}
