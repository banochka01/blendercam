import SwiftUI

struct ConnectView: View {
    @EnvironmentObject private var model: CameraModel
    @FocusState private var focused: Bool

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    field("Адрес", text: model.$host, prompt: "192.168.1.10", keyboard: .numbersAndPunctuation)
                    field("Порт", text: model.$port, prompt: "8765", keyboard: .numberPad)
                    field("Код", text: model.$code, prompt: "000000", keyboard: .numberPad)
                } footer: {
                    if let error = model.error {
                        Text(error).foregroundStyle(.red)
                    } else {
                        Text("В Blender нажми N, открой вкладку BlenderCam и нажми «Включить». Адрес и код появятся там. Телефон и компьютер должны быть в одной сети.")
                    }
                }
                Section {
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
