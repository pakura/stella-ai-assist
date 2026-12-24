import AppKit
import SwiftUI

private struct Reply: Decodable, Sendable {
    let draft: String?
    let error: String?
}

// Only the reviewed selection crosses the pipe. Never put chat text on a command line.
private func generate(_ selection: String) -> Reply {
    let failure = Reply(draft: nil, error: "სტელას გაშვება ვერ მოხერხდა. შეამოწმე ინსტალაცია.")
    guard let script = Bundle.main.path(forResource: "teams", ofType: "py"),
          let python = Bundle.main.infoDictionary?["StellaPython"] as? String,
          let codex = Bundle.main.infoDictionary?["StellaCodex"] as? String else { return failure }
    let process = Process()
    let input = Pipe(), output = Pipe()
    process.executableURL = URL(fileURLWithPath: python)
    process.arguments = ["-I", "-B", "-X", "utf8", script]
    process.environment = [
        "STELLA_CODEX": codex, "HOME": NSHomeDirectory(), "USER": NSUserName(),
        "TMPDIR": NSTemporaryDirectory(), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
        "LANG": "en_US.UTF-8"
    ]
    process.standardInput = input
    process.standardOutput = output
    process.standardError = FileHandle.nullDevice
    do {
        try process.run()
        try input.fileHandleForWriting.write(contentsOf: Data(selection.utf8))
        try input.fileHandleForWriting.close()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        let reply = try JSONDecoder().decode(Reply.self, from: data)
        return process.terminationStatus == 0 || reply.error != nil ? reply : failure
    } catch {
        if process.isRunning { process.terminate() }
        return failure
    }
}

private struct DraftView: View {
    @State var selection: String
    @State private var draft = ""
    @State private var error: String?
    @State private var busy = false
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Image(systemName: "text.bubble.fill")
                    .font(.title).foregroundStyle(.indigo)
                Text("Teams · პასუხის მონახაზი").font(.title2.bold())
                Spacer()
                Button("გასუფთავება") {
                    selection = ""
                    draft = ""
                    error = nil
                    copied = false
                }.disabled(busy)
            }
            HStack {
                Text("მონიშნული ტექსტი").fontWeight(.semibold)
                Spacer()
                Text("\(selection.unicodeScalars.count) / 3000")
                    .monospacedDigit().foregroundStyle(.secondary)
            }
            editor($selection, label: "მონიშნული ტექსტი")
                .disabled(busy)
                .onChange(of: selection) {
                    draft = ""
                    error = nil
                    copied = false
                }
            Text("ღილაკზე დაჭერით ზემოთ მოცემულ ტექსტს OpenAI-ის Codex-ს გადასცემ. წინასწარ წაშალე პირადი და კონფიდენციალური ინფორმაცია.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 12) {
                Button(busy ? "ვამზადებ…" : "მონახაზის მომზადება", action: prepare)
                    .buttonStyle(.borderedProminent).tint(.indigo).controlSize(.large)
                    .disabled(busy || selection.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                              || selection.unicodeScalars.count > 3000)
                if busy { ProgressView().controlSize(.small) }
                if let error {
                    Text(error).foregroundStyle(.red).font(.callout).fixedSize(horizontal: false, vertical: true)
                }
            }
            Divider()
            Text("პასუხი").fontWeight(.semibold)
            editor($draft, label: "პასუხი")
                .disabled(busy).onChange(of: draft) { copied = false }
            HStack {
                Text("გადაამოწმე და ჩასვი Teams-ში. სტელა პასუხს არ აგზავნის.")
                    .font(.callout).foregroundStyle(.secondary)
                Spacer()
                Button {
                    let board = NSPasteboard.general
                    board.clearContents()
                    copied = board.setString(draft, forType: .string)
                } label: {
                    Label(copied ? "დაკოპირდა" : "კოპირება", systemImage: copied ? "checkmark" : "doc.on.doc")
                }.disabled(busy || draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }.padding(22).frame(minWidth: 560, minHeight: 525)
    }

    private func editor(_ value: Binding<String>, label: String) -> some View {
        TextEditor(text: value).font(.body).accessibilityLabel(label)
            .disableAutocorrection(true).scrollContentBackground(.hidden)
            .padding(9).background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).stroke(.quaternary))
    }

    private func prepare() {
        guard !busy else { return }
        let reviewed = selection
        busy = true
        copied = false
        error = nil
        draft = ""
        Task {
            let reply = await Task.detached { generate(reviewed) }.value
            busy = false
            guard selection == reviewed else { return }
            draft = reply.draft ?? ""
            error = reply.error
        }
    }
}

@main
@MainActor
final class StellaTeams: NSObject, NSApplicationDelegate {
    static func main() {
        let app = NSApplication.shared
        let delegate = StellaTeams()
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        func addMenu(_ title: String, _ items: [(String, String, String)]) {
            let submenu = NSMenu(title: title)
            menu.addItem(withTitle: title, action: nil, keyEquivalent: "").submenu = submenu
            for (name, action, key) in items {
                submenu.addItem(withTitle: name, action: Selector(action), keyEquivalent: key)
            }
        }
        addMenu("Stella Teams", [("დახურვა", "performClose:", "w"), ("გასვლა", "terminate:", "q")])
        addMenu("Edit", [("Undo", "undo:", "z"), ("Redo", "redo:", "Z"), ("Cut", "cut:", "x"),
                         ("Copy", "copy:", "c"), ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")])
        NSApp.mainMenu = menu
        NSApp.servicesProvider = self
    }

    func applicationOpenUntitledFile(_ sender: NSApplication) -> Bool {
        show("")
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    @objc func draftReply(_ pasteboard: NSPasteboard, userData: String?,
                          error: AutoreleasingUnsafeMutablePointer<NSString?>) {
        // Chrome may append an object-replacement character for non-text selections.
        guard let text = pasteboard.string(forType: .string)?
                .replacingOccurrences(of: "\u{fffc}", with: " ")
                .trimmingCharacters(in: .whitespacesAndNewlines),
              !text.isEmpty,
              text.unicodeScalars.count <= 3000 else {
            error.pointee = "მონიშნე 1–3000 სიმბოლო."
            return
        }
        show(text)
    }

    private func show(_ text: String) {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 610, height: 555),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable],
                              backing: .buffered, defer: false)
        window.title = "Stella Teams"
        window.isRestorable = false
        window.isReleasedWhenClosed = true
        window.contentView = NSHostingView(rootView: DraftView(selection: text))
        window.center()
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }
}
