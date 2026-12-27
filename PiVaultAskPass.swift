// sudo -A invokes this short-lived UI helper; stdout is sudo's password pipe.
// This is a Pi Vault dialog, not Apple's system authorization dialog.
// Never log, save, pass in arguments, or return the password to the web UI.
import AppKit
import Darwin

var output = stat()
guard getuid() != 0, geteuid() == getuid(),
      fstat(STDOUT_FILENO, &output) == 0,
      (output.st_mode & mode_t(S_IFMT)) == mode_t(S_IFIFO) else { exit(1) }

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let alert = NSAlert()
alert.messageText = "Pi Vault — Restore SD card"
alert.informativeText = "Enter the Mac login password for \(NSUserName()) to authorise the selected SD card restore. The selected card will be erased. Your password is sent only to macOS sudo and is not saved."
alert.alertStyle = .warning
alert.addButton(withTitle: "Authorise restore")
let cancel = alert.addButton(withTitle: "Cancel")
cancel.keyEquivalent = "\u{1b}"
let field = NSSecureTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 28))
field.placeholderString = "Mac login password"
alert.accessoryView = field
alert.window.initialFirstResponder = field
app.activate(ignoringOtherApps: true)
let reply = alert.runModal()
guard reply == .alertFirstButtonReturn, !field.stringValue.isEmpty,
      !field.stringValue.contains("\n"), !field.stringValue.contains("\r") else {
    field.stringValue = ""
    exit(1)
}
let password = field.stringValue
field.stringValue = ""
// Pipe is created and consumed by sudo, not Pi Vault's Python process.
FileHandle.standardOutput.write(Data((password + "\n").utf8))
exit(0)
