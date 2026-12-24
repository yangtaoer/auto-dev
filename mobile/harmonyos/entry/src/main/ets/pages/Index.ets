import { webview } from '@kit.ArkWeb';
import { bundleManager, common } from '@kit.AbilityKit';
import { fileIo, picker } from '@kit.CoreFileKit';
import { promptAction } from '@kit.ArkUI';
import { restoreWorkspaceSession, saveWorkspaceSession } from './DeviceSession';

const WORKSPACE_URL: string = 'https://auto.yangtaoer.com.cn/mobile/';
const DOWNLOAD_PATH: RegExp = /^https:\/\/auto\.yangtaoer\.com\.cn\/api\/(?:artifacts\/[0-9]+|project-qa\/conversations\/[0-9a-f-]{36}\/assets\/[0-9a-f-]{36}\?download=1(?:&review=1)?)$/i;

function isWorkspace(url: string): boolean {
  return url === WORKSPACE_URL || url.startsWith(WORKSPACE_URL + '?') || url.startsWith(WORKSPACE_URL + '#');
}

@Entry
@Component
struct Index {
  private readonly controller: webview.WebviewController = new webview.WebviewController();
  private attached: boolean = false;
  private readonly download: webview.WebDownloadDelegate = new webview.WebDownloadDelegate();
  @State private loading: boolean = true;
  @State private failure: string = '';

  private fail(message: string): void {
    this.failure = message;
    this.loading = false;
  }

  private async openWorkspace(): Promise<void> {
    await restoreWorkspaceSession(WORKSPACE_URL);
    if (this.attached) this.controller.loadUrl(WORKSPACE_URL);
  }

  private context(): common.UIAbilityContext {
    return this.getUIContext().getHostContext() as common.UIAbilityContext;
  }

  private async chooseFiles(event: OnShowFileSelectorEvent): Promise<void> {
    try {
      const options = new picker.DocumentSelectOptions();
      options.maxSelectNumber = event.fileSelector.getMode() === FileSelectorMode.FileOpenMultipleMode ? 6 : 1;
      const files: string[] = await new picker.DocumentViewPicker(this.context()).select(options);
      event.result.handleFileList(files);
    } catch (_) {
      event.result.handleFileList([]);
    }
  }

  private async exportFile(item: webview.WebDownloadItem): Promise<void> {
    const path: string = item.getFullPath();
    if (!path.startsWith(this.context().cacheDir + '/autodev-attachment-')) return;
    try {
      const options = new picker.DocumentSaveOptions();
      options.newFileNames = [item.getSuggestedFileName().replace(/[\\/]/g, '_') || 'AutoDev-attachment'];
      const targets: string[] = await new picker.DocumentViewPicker(this.context()).save(options);
      if (targets.length > 0) {
        const file: fileIo.File = fileIo.openSync(targets[0], fileIo.OpenMode.WRITE_ONLY | fileIo.OpenMode.TRUNC);
        try {
          await fileIo.copyFile(path, file.fd);
        } finally {
          fileIo.closeSync(file);
        }
      }
    } catch (_) {
      promptAction.showToast({ message: '暂时无法保存附件' });
    } finally {
      try { fileIo.unlinkSync(path); } catch (_) {}
    }
  }

  onPageHide(): void {
    if (this.attached) void saveWorkspaceSession(WORKSPACE_URL);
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
      Web({ src: 'about:blank', controller: this.controller })
        .width('100%')
        .height('100%')
        .backgroundColor('#edf1f0')
        .javaScriptAccess(true)
        .fileAccess(false)
        .domStorageAccess(true)
        .geolocationAccess(false)
        .mixedMode(MixedMode.None)
        .multiWindowAccess(false)
        .onControllerAttached(() => {
          this.attached = true;
          try {
            const bundle = bundleManager.getBundleInfoForSelfSync(bundleManager.BundleFlag.GET_BUNDLE_INFO_DEFAULT);
            this.controller.setCustomUserAgent(this.controller.getUserAgent() + ' AutoDevNative/' + bundle.versionName + ' AutoDevHarmony/1');
          } catch (_) {
            // The workspace can still show its web version.
          }
          this.download.onBeforeDownload((item: webview.WebDownloadItem) => {
            if (!DOWNLOAD_PATH.test(item.getUrl())) {
              item.cancel();
              return;
            }
            const id: string = item.getGuid().replace(/[^a-zA-Z0-9_-]/g, '');
            item.start(this.context().cacheDir + '/autodev-attachment-' + id);
          });
          this.download.onDownloadFinish((item: webview.WebDownloadItem) => {
            void this.exportFile(item);
          });
          this.controller.setDownloadDelegate(this.download);
          void this.openWorkspace();
        })
        .onShowFileSelector((event) => {
          if (!event) return false;
          void this.chooseFiles(event);
          return true;
        })
        .onLoadIntercept((event) => {
          if (!event?.data.isMainFrame()) {
            return false;
          }
          const url: string = event.data.getRequestUrl();
          if (isWorkspace(url) || DOWNLOAD_PATH.test(url) || (url === 'about:blank' && this.loading)) return false;
          if (event.data.isRequestGesture() && /^https?:\/\/[^/?#@]+(?:[/?#]|$)/i.test(url)) {
            this.context().startAbility({ action: 'ohos.want.action.viewData', uri: url })
              .catch(() => { promptAction.showToast({ message: '暂时无法打开链接' }); });
          }
          return true;
        })
        .onPageEnd((event) => {
          if (event && isWorkspace(event.url)) {
            this.loading = false;
            void saveWorkspaceSession(WORKSPACE_URL);
          }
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
          Text('AutoDev').fontSize(24).fontWeight(FontWeight.Bold).fontColor('#152a2a')
          if (this.failure.length > 0) {
            Text(this.failure).fontSize(14).fontColor('#4e6663').textAlign(TextAlign.Center)
            Button('重新连接')
              .backgroundColor('#11634f')
              .onClick(() => {
                this.failure = '';
                this.loading = true;
                void this.openWorkspace();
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
