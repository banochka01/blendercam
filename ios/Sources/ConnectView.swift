import SwiftUI

struct ConnectView: View {
    @EnvironmentObject private var model: CameraModel
    @FocusState private var focused: Bool
    @State private var scans = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Button {
                        focused = false
                        scans = true
                    } label: {
                        Label("Сканировать QR-код", systemImage: "qrcode.viewfinder")
                            .foregroundStyle(model.isConnecting ? Color.secondary : .accent)
                    }
                    .disabled(model.isConnecting)
                } footer: {
                    if let error = model.error {
                        Text(error).foregroundStyle(.red)
                    } else {
                        Text("В Blender нажми N, открой вкладку BlenderCam и нажми «Включить». Телефон и компьютер должны быть в одной сети.")
                    }
                }
                Section("Или вручную") {
                    field("Адрес", text: model.$host, prompt: "192.168.1.10", keyboard: .numbersAndPunctuation)
                    field("Порт", text: model.$port, prompt: "8765", keyboard: .numberPad)
                    field("Код", text: model.$code, prompt: "000000", keyboard: .numberPad)
                    Button {
                        focused = false
                        model.connect()
                    } label: {
                        HStack {
                            Text(model.isConnecting ? "Подключение…" : "Подключиться")
                            Spacer()
                            if model.isConnecting { ProgressView() }
                        }
                    }
                    .disabled(!model.canConnect || model.isConnecting)
                }
            }
            .fullScreenCover(isPresented: $scans) {
                ScannerView { url in
                    scans = false
                    model.scanned(url)
                }
            }
            .navigationTitle("BlenderCam")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItemGroup(placement: .keyboard) {
                    Spacer()
                    Button("Готово") { focused = false }
                }
            }
        }
    }

    private func field(_ title: String, text: Binding<String>, prompt: String, keyboard: UIKeyboardType) -> some View {
        LabeledContent(title) {
            TextField(title, text: text, prompt: Text(prompt))
                .keyboardType(keyboard)
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .multilineTextAlignment(.trailing)
                .monospacedDigit()
                .focused($focused)
        }
    }
}
