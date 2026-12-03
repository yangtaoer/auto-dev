import Foundation

enum WorkspaceOrigin {
    private static let host = "auto.yangtaoer.com.cn"
    private static let path = "/mobile/"
    static let home = URL(string: "https://\(host)\(path)")!

    static func contains(_ url: URL?) -> Bool {
        guard let url, let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return false
        }
        return components.scheme?.lowercased() == "https"
            && components.host?.lowercased() == host
            && (components.port == nil || components.port == 443)
            && components.user == nil && components.password == nil
            && components.percentEncodedPath == path
    }
}
