import SwiftUI

@main
struct AutoDevApp: App {
    var body: some Scene {
        WindowGroup {
            WorkspaceScreen()
                .ignoresSafeArea(.container)
                .preferredColorScheme(.light)
        }
    }
}

private struct WorkspaceScreen: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> WorkspaceViewController {
        WorkspaceViewController()
    }

    func updateUIViewController(_ controller: WorkspaceViewController, context: Context) {}
}
