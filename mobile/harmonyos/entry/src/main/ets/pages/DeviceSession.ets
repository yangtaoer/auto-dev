import { asset } from '@kit.AssetStoreKit';
import { util } from '@kit.ArkTS';
import { webview } from '@kit.ArkWeb';

const COOKIE: string = 'autodev_session';
const TOKEN: RegExp = /^[A-Za-z0-9_-]{43}$/;
const ALIAS: Uint8Array = new util.TextEncoder().encodeInto('autodev.workspace.session');

function nativeToken(origin: string): string {
  const header: string = webview.WebCookieManager.fetchCookieSync(origin);
  const match: RegExpExecArray | null = /(?:^|;\s*)autodev_session=([A-Za-z0-9_-]{43})(?:$|;)/.exec(header);
  return match ? match[1] : '';
}

function alias(): asset.AssetMap {
  const query: asset.AssetMap = new Map<asset.Tag, asset.Value>();
  query.set(asset.Tag.ALIAS, ALIAS);
  return query;
}

export async function saveWorkspaceSession(origin: string): Promise<void> {
  try {
    const token: string = nativeToken(origin);
    const attributes: asset.AssetMap = alias();
    if (!TOKEN.test(token)) {
      await asset.remove(attributes);
    } else {
      attributes.set(asset.Tag.SECRET, new util.TextEncoder().encodeInto(token));
      attributes.set(asset.Tag.ACCESSIBILITY, asset.Accessibility.DEVICE_FIRST_UNLOCKED);
      attributes.set(asset.Tag.CONFLICT_RESOLUTION, asset.ConflictResolution.OVERWRITE);
      await asset.add(attributes);
    }
  } catch (_) {
    // The ArkWeb persistent cookie remains the primary store.
  }
  try {
    await webview.WebCookieManager.saveCookieAsync();
  } catch (_) {
  }
}

export async function restoreWorkspaceSession(origin: string): Promise<void> {
  try {
    if (nativeToken(origin)) return;
    const query: asset.AssetMap = alias();
    query.set(asset.Tag.RETURN_TYPE, asset.ReturnType.ALL);
    const matches: asset.AssetMap[] = await asset.query(query);
    const value: asset.Value | undefined = matches[0]?.get(asset.Tag.SECRET);
    if (!(value instanceof Uint8Array)) return;
    const token: string = util.TextDecoder.create('utf-8').decodeToString(value);
    if (TOKEN.test(token)) {
      const cookie: string = COOKIE + '=' + token + '; Path=/; Max-Age=34560000; Secure; HttpOnly; SameSite=Strict';
      await webview.WebCookieManager.configCookie(origin, cookie);
    }
  } catch (_) {
  }
}
