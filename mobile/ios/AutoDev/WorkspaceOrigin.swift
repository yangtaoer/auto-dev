import Foundation

enum WorkspaceOrigin {
    private static let host = "auto.yangtaoer.com.cn"
    private static let path = "/mobile/"
    static let home = URL(string: "https://\(host)\(path)")!

    private static func service(_ url: URL?) -> URLComponents? {
        guard let url, let components = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }
        let allowed = components.scheme?.lowercased() == "https"
            && components.host?.lowercased() == host
            && (components.port == nil || components.port == 443)
            && components.user == nil && components.password == nil
        return allowed ? components : nil
    }

    static func contains(_ url: URL?) -> Bool {
        service(url)?.percentEncodedPath == path
    }

    static func attachment(_ url: URL?) -> Bool {
        guard let components = service(url) else { return false }
        if components.percentEncodedPath.range(of: "^/api/artifacts/[0-9]+$", options: .regularExpression) != nil {
            return components.percentEncodedQuery == nil
        }
        guard components.queryItems?.contains(where: { $0.name == "download" && $0.value == "1" }) == true else {
            return false
        }
        let parts = components.percentEncodedPath.split(separator: "/")
        return parts.count == 6 && parts[0] == "api" && parts[1] == "project-qa"
            && parts[2] == "conversations" && UUID(uuidString: String(parts[3])) != nil
            && parts[4] == "assets" && UUID(uuidString: String(parts[5])) != nil
    }

    static func external(_ url: URL) -> Bool {
        guard let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let scheme = components.scheme?.lowercased() else { return false }
        return (scheme == "https" || scheme == "http") && components.host != nil
            && components.user == nil && components.password == nil
    }
}
