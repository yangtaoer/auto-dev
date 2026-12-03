import UIKit
import WebKit

final class WorkspaceViewController: UIViewController, WKNavigationDelegate {
    private let background = UIColor(red: 237 / 255, green: 241 / 255, blue: 240 / 255, alpha: 1)
    private let accent = UIColor(red: 17 / 255, green: 99 / 255, blue: 79 / 255, alpha: 1)
    private let progress = UIActivityIndicatorView(style: .medium)
    private let feedback = UIView()
    private let message = UILabel()
    private let refresh = UIRefreshControl()
    private let retry = UIButton(type: .system)
    private var hasError = false

    private let webView: WKWebView = {
        let configuration = WKWebViewConfiguration()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = true
        configuration.websiteDataStore = .default()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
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
        webView.load(URLRequest(url: WorkspaceOrigin.home, timeoutInterval: 30))
    }

    @objc private func refreshWorkspace() {
        // Preserve the form when a user pulls down while filling in a submission.
        guard webView.url?.fragment != "submit" else {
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
        let allowed = navigationAction.targetFrame?.isMainFrame == true
            && WorkspaceOrigin.contains(navigationAction.request.url)
        decisionHandler(allowed ? .allow : .cancel)
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationResponse: WKNavigationResponse,
        decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void
    ) {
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
