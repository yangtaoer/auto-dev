import UIKit
import WebKit
import Security

final class WorkspaceViewController: UIViewController, WKNavigationDelegate, WKDownloadDelegate, WKHTTPCookieStoreObserver {
    private let background = UIColor(red: 237 / 255, green: 241 / 255, blue: 240 / 255, alpha: 1)
    private let accent = UIColor(red: 17 / 255, green: 99 / 255, blue: 79 / 255, alpha: 1)
    private let progress = UIActivityIndicatorView(style: .medium)
    private let feedback = UIView()
    private let message = UILabel()
    private let refresh = UIRefreshControl()
    private let retry = UIButton(type: .system)
    private var hasError = false
    private var downloadFiles: [ObjectIdentifier: URL] = [:]

    private let webView: WKWebView = {
        let configuration = WKWebViewConfiguration()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.websiteDataStore = .default()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        if let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String {
            configuration.applicationNameForUserAgent = [configuration.applicationNameForUserAgent, "AutoDevNative/\(version)"]
                .compactMap { $0 }.joined(separator: " ")
        }
        return WKWebView(frame: .zero, configuration: configuration)
    }()

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = background
        configureWebView()
        configureFeedback()
        openWorkspace()
    }

    private func configureWebView() {
        webView.navigationDelegate = self
        webView.configuration.websiteDataStore.httpCookieStore.add(self)
        webView.allowsBackForwardNavigationGestures = true
        webView.underPageBackgroundColor = background
        webView.scrollView.contentInsetAdjustmentBehavior = .never
        refresh.tintColor = accent
        refresh.addTarget(self, action: #selector(refreshWorkspace), for: .valueChanged)
        webView.scrollView.refreshControl = refresh
        webView.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(webView)

        let safe = view.safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: safe.topAnchor),
            webView.bottomAnchor.constraint(equalTo: safe.bottomAnchor),
            webView.leadingAnchor.constraint(equalTo: safe.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: safe.trailingAnchor),
        ])
    }

    private func configureFeedback() {
        feedback.backgroundColor = background
        feedback.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(feedback)

        message.font = .preferredFont(forTextStyle: .body)
        message.adjustsFontForContentSizeCategory = true
        message.textAlignment = .center
        message.numberOfLines = 0
        message.textColor = .secondaryLabel
        progress.color = accent
        progress.hidesWhenStopped = true

        var buttonStyle = UIButton.Configuration.filled()
        buttonStyle.title = "重新连接"
        buttonStyle.baseBackgroundColor = accent
        buttonStyle.cornerStyle = .medium
        retry.configuration = buttonStyle
        retry.addTarget(self, action: #selector(openWorkspace), for: .touchUpInside)

        let stack = UIStackView(arrangedSubviews: [progress, message, retry])
        stack.axis = .vertical
        stack.alignment = .center
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        feedback.addSubview(stack)

        let safe = view.safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            feedback.topAnchor.constraint(equalTo: safe.topAnchor),
            feedback.bottomAnchor.constraint(equalTo: safe.bottomAnchor),
            feedback.leadingAnchor.constraint(equalTo: safe.leadingAnchor),
            feedback.trailingAnchor.constraint(equalTo: safe.trailingAnchor),
            stack.centerXAnchor.constraint(equalTo: feedback.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: feedback.centerYAnchor),
            stack.leadingAnchor.constraint(greaterThanOrEqualTo: feedback.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(lessThanOrEqualTo: feedback.trailingAnchor, constant: -24),
            message.widthAnchor.constraint(lessThanOrEqualToConstant: 340),
            retry.heightAnchor.constraint(greaterThanOrEqualToConstant: 44),
        ])
    }

    @objc private func openWorkspace() {
        hasError = false
        message.text = "正在连接工作台"
        retry.isHidden = true
        feedback.isHidden = false
        progress.startAnimating()
        let store = webView.configuration.websiteDataStore.httpCookieStore
        store.getAllCookies { [weak self] cookies in
            guard let self else { return }
            if cookies.contains(where: Self.isSessionCookie) {
                self.loadWorkspace()
            } else if let token = DeviceSession.read(), DeviceSession.valid(token) {
                let header = "autodev_session=\(token); Path=/; Max-Age=34560000; Secure; HttpOnly; SameSite=Strict"
                if let cookie = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": header], for: WorkspaceOrigin.home).first,
                   Self.isSessionCookie(cookie), cookie.isHTTPOnly {
                    store.setCookie(cookie) { [weak self] in self?.loadWorkspace() }
                } else {
                    self.loadWorkspace()
                }
            } else {
                self.loadWorkspace()
            }
        }
    }

    private func loadWorkspace() {
        webView.load(URLRequest(url: WorkspaceOrigin.home, timeoutInterval: 30))
    }

    private static func isSessionCookie(_ cookie: HTTPCookie) -> Bool {
        cookie.name == "autodev_session" && cookie.domain == WorkspaceOrigin.home.host
            && cookie.path == "/" && cookie.isSecure
    }

    func cookiesDidChange(in cookieStore: WKHTTPCookieStore) {
        cookieStore.getAllCookies { cookies in
            DeviceSession.write(cookies.first(where: Self.isSessionCookie)?.value)
        }
    }

    @objc private func refreshWorkspace() {
        // Preserve the form when a user pulls down while filling in a submission.
        let chatOpen = webView.url.flatMap {
            URLComponents(url: $0, resolvingAgainstBaseURL: false)?.queryItems
        }?.contains(where: { $0.name == "view" && ($0.value == "qa" || $0.value == "intake") }) == true
        guard webView.url?.fragment != "submit", !chatOpen else {
            refresh.endRefreshing()
            return
        }
        if WorkspaceOrigin.contains(webView.url) {
            hasError = false
            webView.reload()
        } else {
            openWorkspace()
        }
    }

    private func showFailure(_ description: String) {
        hasError = true
        progress.stopAnimating()
        refresh.endRefreshing()
        message.text = description
        retry.isHidden = false
        feedback.isHidden = false
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        let url = navigationAction.request.url
        if navigationAction.sourceFrame.isMainFrame && WorkspaceOrigin.attachment(url) {
            decisionHandler(navigationAction.shouldPerformDownload ? .download : .allow)
        } else if navigationAction.targetFrame?.isMainFrame == true && WorkspaceOrigin.contains(url) {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
            if navigationAction.navigationType == .linkActivated,
               navigationAction.sourceFrame.isMainFrame, WorkspaceOrigin.contains(webView.url),
               let url, WorkspaceOrigin.external(url) {
                UIApplication.shared.open(url)
            }
        }
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
        if WorkspaceOrigin.attachment(navigationResponse.response.url) {
            let status = (navigationResponse.response as? HTTPURLResponse)?.statusCode
            decisionHandler(status == 200 ? .download : .cancel)
            return
        }
        guard WorkspaceOrigin.contains(navigationResponse.response.url) else {
            decisionHandler(.cancel)
            if navigationResponse.isForMainFrame {
                showFailure("工作台地址已变更，请稍后重试。")
            }
            return
        }
        if navigationResponse.isForMainFrame,
           let response = navigationResponse.response as? HTTPURLResponse, response.statusCode >= 400 {
            decisionHandler(.cancel)
            showFailure("工作台暂不可用，请稍后重试。")
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(
        _ download: WKDownload, decideDestinationUsing response: URLResponse,
        suggestedFilename: String, completionHandler: @escaping (URL?) -> Void
    ) {
        guard WorkspaceOrigin.attachment(response.url) else { completionHandler(nil); return }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        let filename = (suggestedFilename as NSString).lastPathComponent
        let safeName = ["", ".", ".."].contains(filename) ? "AutoDev-attachment" : filename
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
            let file = directory.appendingPathComponent(safeName)
            downloadFiles[ObjectIdentifier(download)] = file
            completionHandler(file)
        } catch {
            completionHandler(nil)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloadFiles.removeValue(forKey: ObjectIdentifier(download)) else { return }
        let share = UIActivityViewController(activityItems: [file], applicationActivities: nil)
        share.popoverPresentationController?.sourceView = view
        share.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1)
        share.completionWithItemsHandler = { _, _, _, _ in
            try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
        }
        present(share, animated: true)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let file = downloadFiles.removeValue(forKey: ObjectIdentifier(download)) {
            try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
        }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        progress.stopAnimating()
        refresh.endRefreshing()
        if !hasError && WorkspaceOrigin.contains(webView.url) {
            feedback.isHidden = true
        }
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        handleNavigationError(error)
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        handleNavigationError(error)
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        showFailure("工作台连接已中断，请重新连接。")
    }

    private func handleNavigationError(_ error: Error) {
        let underlying = error as NSError
        if underlying.domain == NSURLErrorDomain && underlying.code == NSURLErrorCancelled {
            refresh.endRefreshing()
            return
        }
        showFailure("连接失败，请检查网络后重试。")
    }
}

private enum DeviceSession {
    private static var item: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "com.yangtaoer.autodev.session",
         kSecAttrAccount as String: "workspace"]
    }

    static func valid(_ value: String) -> Bool {
        value.range(of: "^[A-Za-z0-9_-]{43}$", options: .regularExpression) != nil
    }

    static func read() -> String? {
        var query = item
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let bytes = result as? Data else { return nil }
        return String(data: bytes, encoding: .utf8)
    }

    static func write(_ token: String?) {
        guard let token, valid(token) else {
            SecItemDelete(item as CFDictionary)
            return
        }
        let attributes = [kSecValueData as String: Data(token.utf8)]
        if SecItemUpdate(item as CFDictionary, attributes as CFDictionary) == errSecItemNotFound {
            var query = item
            query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            query[kSecValueData as String] = Data(token.utf8)
            SecItemAdd(query as CFDictionary, nil)
        }
    }
}
