// Cross-platform confirm helper.
// Alert.alert with multiple buttons is a no-op on react-native-web, so we
// fall back to window.confirm on web and use Alert on native.
//
// The confirmed action's rejection is awaited and surfaced: previously
// `Promise.resolve(onConfirm())` swallowed every failure, so a failed
// wallet delete looked exactly like a successful one.
import { Alert, Platform } from 'react-native';
import { t } from '@/src/lib/i18n';

export async function confirmAction(
  title: string,
  message: string | undefined,
  onConfirm: () => void | Promise<void>,
  opts: { confirmLabel?: string; destructive?: boolean } = {},
): Promise<boolean> {
  const { confirmLabel, destructive = false } = opts;
  const confirmText = confirmLabel || t('common.confirm');
  const cancelText = t('common.cancel');

  const run = async () => {
    try {
      await onConfirm();
    } catch (cause: any) {
      // A confirmed action that fails must never vanish silently — the user
      // believed it happened. Surface the failure in the same dialog idiom.
      const detail = cause?.message || t('common.error');
      if (Platform.OS === 'web') {
        if (typeof window !== 'undefined') window.alert(detail);
      } else {
        Alert.alert(t('common.error'), detail);
      }
    }
  };

  if (Platform.OS === 'web') {
    const ok = typeof window !== 'undefined'
      ? window.confirm(message ? `${title}\n\n${message}` : title)
      : true;
    if (ok) await run();
    return ok;
  }
  return new Promise((resolve) => {
    Alert.alert(title, message, [
      { text: cancelText, style: 'cancel', onPress: () => resolve(false) },
      { text: confirmText, style: destructive ? 'destructive' : 'default', onPress: () => { void run().then(() => resolve(true)); } },
    ]);
  });
}
