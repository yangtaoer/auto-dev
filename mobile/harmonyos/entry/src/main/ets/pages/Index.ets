import { webview } from '@kit.ArkWeb';

const WORKSPACE_URL: string = 'https://auto.yangtaoer.com.cn/mobile/';

@Entry
@Component
struct Index {
  private readonly controller: webview.WebviewController = new webview.WebviewController();
  private attached: boolean = false;
  @State private loading: boolean = true;
  @State private failure: string = '';

  private fail(message: string): void {
    this.failure = message;
    this.loading = false;
  }

  onBackPress(): boolean {
    if (this.attached && this.controller.accessBackward()) {
      this.controller.backward();
      return true;
    }
    return false;
  }

  build() {
    Stack({ alignContent: Alignment.Center }) {
      Web({ src: WORKSPACE_URL, controller: this.controller })
        .width('100%')
        .height('100%')
        .backgroundColor('#edf1f0')
        .javaScriptAccess(true)
        .fileAccess(false)
        .domStorageAccess(false)
        .geolocationAccess(false)
        .mixedMode(MixedMode.None)
        .multiWindowAccess(false)
        .onControllerAttached(() => {
          this.attached = true;
        })
        .onLoadIntercept((event) => {
          if (!event?.data.isMainFrame()) {
            return false;
          }
          const url: string = event.data.getRequestUrl();
          return url !== WORKSPACE_URL && !url.startsWith(WORKSPACE_URL + '#');
        })
        .onPageEnd(() => {
          this.loading = false;
        })
        .onErrorReceive((event) => {
          if (event?.request.isMainFrame()) {
            this.fail('连接失败，请检查网络后重试。');
          }
        })
        .onHttpErrorReceive((event) => {
          if (event?.request.isMainFrame()) {
            this.fail('工作台暂不可用，请稍后重试。');
          }
        })
      if (this.loading || this.failure.length > 0) {
        Column({ space: 14 }) {
          Image($r('app.media.app_icon')).width(64).height(64)
          Text('AutoDev 管理端').fontSize(24).fontWeight(FontWeight.Bold).fontColor('#152a2a')
          if (this.failure.length > 0) {
            Text(this.failure).fontSize(14).fontColor('#4e6663').textAlign(TextAlign.Center)
            Button('重新连接')
              .backgroundColor('#11634f')
              .onClick(() => {
                this.failure = '';
                this.loading = true;
                this.controller.loadUrl(WORKSPACE_URL);
              })
          } else {
            LoadingProgress().width(24).height(24).color('#11634f')
          }
        }
        .width('100%')
        .height('100%')
        .padding(24)
        .justifyContent(FlexAlign.Center)
        .backgroundColor('#edf1f0')
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#edf1f0')
  }
}
