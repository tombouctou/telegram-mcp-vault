// tgvault — Touch ID gate + encrypted store for telegram-mcp session strings.
//
// The AES-256 key lives in the login keychain (service "tgvault", account "master"),
// with an ACL that trusts only this binary: any other program asking for it gets a
// keychain password prompt. Sessions are kept as one AES-GCM blob (JSON {label: session}).
//
//   tgvault init                     create the key (once)
//   tgvault update <file> <reason>   Touch ID; stdin JSON {label: session|null} merged into <file>
//   tgvault unlock <file> <reason>   Touch ID; prints the decrypted JSON to stdout
//   tgvault labels <file> <reason>   Touch ID; prints the labels only
//   tgvault confirm <reason>         Touch ID only; exit 0 = confirmed
//
// Exit codes: 0 ok, 2 not confirmed / cancelled, 3 keychain, 4 crypto/file, 64 usage.

import CryptoKit
import Foundation
import LocalAuthentication
import Security

let service = "tgvault"
let account = "master"

func fail(_ msg: String, _ code: Int32) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(code)
}

func confirm(_ reason: String) {
    let ctx = LAContext()
    ctx.localizedCancelTitle = "Cancel"
    var err: NSError?
    guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else {
        fail("authentication unavailable: \(err?.localizedDescription ?? "?")", 2)
    }
    let sem = DispatchSemaphore(value: 0)
    var ok = false
    var why = ""
    ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { success, e in
        ok = success
        why = e?.localizedDescription ?? ""
        sem.signal()
    }
    if sem.wait(timeout: .now() + 120) == .timedOut { fail("not confirmed: timeout", 2) }
    if !ok { fail("not confirmed: \(why)", 2) }
}

func selfAccess() -> SecAccess {
    var app: SecTrustedApplication?
    guard SecTrustedApplicationCreateFromPath(nil, &app) == errSecSuccess, let app else {
        fail("cannot describe this binary for the keychain ACL", 3)
    }
    var access: SecAccess?
    guard SecAccessCreate("tgvault master key" as CFString, [app] as CFArray, &access) == errSecSuccess,
          let access else { fail("cannot create keychain ACL", 3) }
    return access
}

func readKey() -> SymmetricKey {
    let q: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: service,
        kSecAttrAccount as String: account,
        kSecReturnData as String: true,
    ]
    var out: CFTypeRef?
    let st = SecItemCopyMatching(q as CFDictionary, &out)
    guard st == errSecSuccess, let data = out as? Data, data.count == 32 else {
        fail("keychain read failed (\(st)); run `tgvault init` first", 3)
    }
    return SymmetricKey(data: data)
}

func initKey() {
    let probe: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: service,
        kSecAttrAccount as String: account,
    ]
    if SecItemCopyMatching(probe as CFDictionary, nil) == errSecSuccess {
        fail("key already exists; refusing to overwrite", 3)
    }
    var bytes = [UInt8](repeating: 0, count: 32)
    guard SecRandomCopyBytes(kSecRandomDefault, 32, &bytes) == errSecSuccess else { fail("no randomness", 3) }
    let add: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: service,
        kSecAttrAccount as String: account,
        kSecAttrLabel as String: "tgvault (telegram-mcp sessions key)",
        kSecValueData as String: Data(bytes),
        kSecAttrAccess as String: selfAccess(),
    ]
    let st = SecItemAdd(add as CFDictionary, nil)
    guard st == errSecSuccess else { fail("keychain add failed (\(st))", 3) }
    print("key created")
}

func load(_ path: String, _ key: SymmetricKey) -> [String: String] {
    guard FileManager.default.fileExists(atPath: path) else { return [:] }
    guard let blob = FileManager.default.contents(atPath: path) else { fail("cannot read \(path)", 4) }
    do {
        let box = try AES.GCM.SealedBox(combined: blob)
        let plain = try AES.GCM.open(box, using: key, authenticating: Data("tgvault-v1".utf8))
        guard let obj = try JSONSerialization.jsonObject(with: plain) as? [String: String] else {
            fail("vault content is not a JSON object", 4)
        }
        return obj
    } catch { fail("cannot decrypt \(path): \(error)", 4) }
}

func save(_ path: String, _ dict: [String: String], _ key: SymmetricKey) {
    do {
        let plain = try JSONSerialization.data(withJSONObject: dict, options: [.sortedKeys])
        let box = try AES.GCM.seal(plain, using: key, authenticating: Data("tgvault-v1".utf8))
        let tmp = path + ".tmp"
        FileManager.default.createFile(atPath: tmp, contents: box.combined!,
                                       attributes: [.posixPermissions: 0o600])
        _ = try FileManager.default.replaceItemAt(URL(fileURLWithPath: path),
                                                  withItemAt: URL(fileURLWithPath: tmp))
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: path)
    } catch { fail("cannot write \(path): \(error)", 4) }
}

let a = CommandLine.arguments
guard a.count >= 2 else { fail("usage: tgvault init|update|unlock|labels|confirm …", 64) }
switch a[1] {
case "init":
    initKey()
case "confirm" where a.count == 3:
    confirm(a[2])
case "unlock" where a.count == 4, "labels" where a.count == 4:
    confirm(a[3])
    let d = load(a[2], readKey())
    if a[1] == "labels" {
        print(d.keys.sorted().joined(separator: "\n"))
    } else {
        let out = try! JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])
        FileHandle.standardOutput.write(out)
    }
case "update" where a.count == 4:
    let input = FileHandle.standardInput.readDataToEndOfFile()
    guard let patch = (try? JSONSerialization.jsonObject(with: input)) as? [String: Any] else {
        fail("stdin must be a JSON object {label: session|null}", 64)
    }
    confirm(a[3])
    let key = readKey()
    var d = load(a[2], key)
    for (k, v) in patch {
        if let s = v as? String, !s.isEmpty { d[k] = s } else { d.removeValue(forKey: k) }
    }
    save(a[2], d, key)
    print("vault now holds: \(d.keys.sorted().joined(separator: ", "))")
default:
    fail("usage: tgvault init | update <file> <reason> | unlock <file> <reason> | labels <file> <reason> | confirm <reason>", 64)
}
