import React, { useCallback, useState } from 'react';
import { View, TouchableOpacity, Alert } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter, useFocusEffect } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';

import { useTheme } from '@/src/theme/ThemeProvider';
import { useAuth } from '@/src/auth/AuthProvider';
import { spacing, radius, font, cv } from '@/src/theme/tokens';
import { api } from '@/src/api/client';
import { Screen, Card, H2, Body, Label, EmptyState, Button } from '@/src/components/ui';
import { MoneyValue } from '@/src/components/MoneyValue';
import { useI18n } from '@/src/lib/I18nProvider';
import { systemCategoryLabel } from '@/src/lib/categories';

export default function Recurring() {
  const { colors } = useTheme();
  const { user } = useAuth();
  const router = useRouter();
  const { t } = useI18n();
  const [items, setItems] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [markingId, setMarkingId] = useState<string | null>(null);
  const cur = user?.currency || 'USD';

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const r = await api.recurring();
      const nextItems = Array.isArray(r?.recurring)
        ? r.recurring
        : Array.isArray(r?.items)
          ? r.items
          : Array.isArray(r)
            ? r
            : [];
      setItems(nextItems);
    } catch (cause) {
      console.error('[Recurring] failed to load', cause);
      setError(t('recurring.loadError'));
    } finally {
      setLoading(false);
    }
  }, [t]);
  useFocusEffect(useCallback(() => { load(); }, [load]));

  const monthlyTotal = items
    .filter((i) => i.active && i.type === 'expense')
    .reduce((sum, i) => {
      const mult = i.frequency === 'weekly' ? 4.33 : i.frequency === 'yearly' ? 1 / 12 : 1;
      return sum + cv(i, 'amount') * mult;
    }, 0);

  const markPaid = async (id: string, name: string) => {
    // One in-flight payment at a time: the backend logs a transaction per
    // call, so a double-tap would double-charge the wallet.
    if (markingId) return;
    Alert.alert(t('recurring.markPaidTitle'), t('recurring.markPaidMessage', { name }), [
      { text: t('common.cancel'), style: 'cancel' },
      { text: t('recurring.markPaidConfirm'), onPress: async () => {
        setMarkingId(id);
        try {
          await api.markRecurringPaid(id);
          await load();
        } catch (cause: any) {
          // A failed mark-paid must be visible: the user believes the bill
          // was paid and the wallet charged. 409 means another device just
          // posted this occurrence — tell them to refresh rather than retry.
          const message = cause?.status === 409
            ? t('recurring.alreadyPosted')
            : (cause?.message || t('common.error'));
          Alert.alert(t('common.error'), message);
        } finally { setMarkingId(null); }
      } },
    ]);
  };

  return (
    <Screen>
      <SafeAreaView style={{ flex: 1 }} edges={['top', 'bottom']}>
        <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: spacing.xl, paddingTop: spacing.md }}>
          <View style={{ flexDirection: 'row', alignItems: 'center' }}>
            <TouchableOpacity testID="recurring-back" accessibilityRole="button" accessibilityLabel={t('navigation.back')} hitSlop={10} onPress={() => router.back()}><Ionicons name="chevron-back" size={24} color={colors.onSurface} /></TouchableOpacity>
            <H2 style={{ marginLeft: spacing.md }}>{t('recurring.title')}</H2>
          </View>
          <TouchableOpacity testID="recurring-add-btn" accessibilityRole="button" accessibilityLabel={t('recurring.empty.action')} onPress={() => router.push('/recurring/new')}
            style={{ width: 36, height: 36, borderRadius: 18, backgroundColor: colors.brandPrimary, alignItems: 'center', justifyContent: 'center' }}>
            <Ionicons name="add" size={18} color={colors.onBrand} />
          </TouchableOpacity>
        </View>

        <View style={{ padding: spacing.xl, paddingBottom: 0 }}>
          <Card style={{ backgroundColor: colors.inverse }}>
            <Label style={{ color: colors.onInverse, opacity: 0.6 }}>{t('recurring.spend')}</Label>
            <View style={{ flexDirection: 'row', alignItems: 'baseline', marginTop: 4 }}><MoneyValue value={monthlyTotal} currency={cur} style={{ color: colors.onInverse, fontFamily: font.displayBold, fontSize: 26 }} /><Body style={{ color: colors.onInverse, opacity: 0.6, fontSize: 14 }}> {t('recurring.monthEquivalent')}</Body></View>
          </Card>
        </View>

        <View style={{ flex: 1, padding: spacing.xl, gap: spacing.sm }}>
          {loading ? (
            <Card testID="recurring-loading"><Body>{t('common.loading')}</Body></Card>
          ) : error ? (
            <Card testID="recurring-error">
              <Body style={{ color: colors.error }}>{error}</Body>
              <Button testID="recurring-retry" label={t('common.retry')} onPress={load} style={{ marginTop: spacing.md, alignSelf: 'flex-start' }} />
            </Card>
          ) : items.length === 0 ? (
            <EmptyState testID="recurring-empty" title={t('recurring.empty.title')} subtitle={t('recurring.empty.subtitle')}
              actionLabel={t('recurring.empty.action')} onAction={() => router.push('/recurring/new')} />
          ) : items.map((r) => {
            const overdue = r.days_until !== null && r.days_until < 0;
            const dueSoon = r.days_until !== null && r.days_until >= 0 && r.days_until <= 3;
            const dueColor = overdue ? colors.error : dueSoon ? colors.warning : colors.onSurface2;
            const dueText = overdue ? t('recurring.overdue', { days: Math.abs(r.days_until) }) : r.days_until === 0 ? t('recurring.dueToday') : t('recurring.dueIn', { days: r.days_until });
            return (
              <Card key={r.id} testID={`recurring-card-${r.id}`} onPress={() => router.push(`/recurring/${r.id}`)}>
                <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                  <View style={{ flex: 1 }}>
                    <Body style={{ fontFamily: font.textBold, fontSize: 15 }}>{r.name}</Body>
                    <Body muted style={{ marginTop: 2, fontSize: 12 }}>{systemCategoryLabel(r.category, t)} · {dueText}</Body>
                  </View>
                  <View style={{ alignItems: 'flex-end' }}>
                    <MoneyValue value={r.type === 'income' ? cv(r, 'amount') : -Math.abs(cv(r, 'amount'))} currency={cur} style={{ color: r.type === 'income' ? colors.success : colors.onSurface, fontFamily: font.displayBold }} />
                    <Body muted style={{ fontSize: 11, marginTop: 2 }}>{t(`recurring.${r.frequency}`)}</Body>
                  </View>
                </View>
                <TouchableOpacity testID={`recurring-mark-paid-${r.id}`} onPress={() => markPaid(r.id, r.name)}
                  disabled={markingId === r.id}
                  style={{ marginTop: spacing.md, paddingVertical: 8, borderRadius: radius.md, alignItems: 'center', backgroundColor: colors.surface2, opacity: markingId === r.id ? 0.5 : 1 }}>
                  <Body style={{ fontFamily: font.textMedium, fontSize: 13, color: dueColor }}>{t('recurring.markPaid')}</Body>
                </TouchableOpacity>
              </Card>
            );
          })}
        </View>
      </SafeAreaView>
    </Screen>
  );
}
