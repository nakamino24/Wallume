import React, { useCallback, useMemo, useRef, useState } from 'react';
import { View, TouchableOpacity, Alert } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useLocalSearchParams, useRouter, useFocusEffect } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';

import { useTheme } from '@/src/theme/ThemeProvider';
import { useAuth } from '@/src/auth/AuthProvider';
import { spacing, radius, font, cv } from '@/src/theme/tokens';
import { api } from '@/src/api/client';
import { Screen, Card, H1, H2, Body, Label, Button, Input, ProgressBar } from '@/src/components/ui';
import { MoneyInput } from '@/src/components/MoneyInput';
import { MoneyValue } from '@/src/components/MoneyValue';
import { KeyboardAwareContainer } from '@/src/components/KeyboardAwareContainer';
import { SkeletonCard } from '@/src/components/Skeleton';
import { t } from '@/src/lib/i18n';
import { planKindLabel } from '@/src/components/plans/PlanCard';

const planIcon: Record<string, any> = { wedding: 'heart-outline', house: 'home-outline', car: 'car-sport-outline', vacation: 'airplane-outline' };

export default function PlanDetail() {
  const { colors } = useTheme();
  const { user } = useAuth();
  const router = useRouter();
  const { id } = useLocalSearchParams<{ id: string }>();
  const [plan, setPlan] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [newItemLabel, setNewItemLabel] = useState('');
  const [newItemAmount, setNewItemAmount] = useState('');
  const persistSeq = useRef(0);

  const load = useCallback(async () => {
    setLoadError('');
    try {
      const r = await api.plans();
      setPlan((r.plans || []).find((p: any) => p.id === id) || null);
    } catch (cause: any) {
      console.error('[PlanDetail] failed to load plan', cause);
      setLoadError(t('data.loadError'));
    } finally {
      setLoading(false);
    }
  }, [id]);
  useFocusEffect(useCallback(() => { load(); }, [load]));

  const cur = user?.currency || 'USD';

  const totals = useMemo(() => {
    if (!plan) return { paid: 0, allocated: 0 };
    const paid = (plan.items || []).reduce((s: number, i: any) => s + cv(i, 'paid'), 0);
    const allocated = (plan.items || []).reduce((s: number, i: any) => s + cv(i, 'amount'), 0);
    return { paid, allocated };
  }, [plan]);

  if (loading) {
    return <Screen><SafeAreaView style={{ flex: 1, padding: spacing.xl }}><SkeletonCard /></SafeAreaView></Screen>;
  }
  if (loadError) {
    return (
      <Screen><SafeAreaView style={{ flex: 1, padding: spacing.xl, gap: spacing.md }}>
        <Body style={{ color: colors.error }}>{loadError}</Body>
        <Button label={t('common.retry')} onPress={load} />
        <Button variant="ghost" label={t('navigation.back')} onPress={() => router.back()} />
      </SafeAreaView></Screen>
    );
  }
  if (!plan) {
    return (
      <Screen><SafeAreaView style={{ flex: 1, padding: spacing.xl, gap: spacing.md }}>
        <Body muted>{t('plan.notFound')}</Body>
        <Button label={t('navigation.back')} onPress={() => router.back()} />
      </SafeAreaView></Screen>
    );
  }

  const budget = cv(plan, 'total_budget');
  const progress = budget > 0 ? Math.min(1, totals.paid / budget) : 0;

  // Optimistic checklist edits roll back on failure: previously a rejected
  // update left local state diverged from the server, and the edit was
  // silently lost on the next load. Uses functional state to avoid stale closures.
  // persistSeq ensures an out-of-order failure doesn't roll back newer edits.
  const persistItems = async (nextItems: any[]) => {
    const seq = ++persistSeq.current;
    let snapshot: any = null;
    setPlan((prev: any) => {
      snapshot = prev;
      return prev ? { ...prev, items: nextItems } : prev;
    });
    try {
      await api.updatePlan(id!, { items: nextItems });
    } catch (cause: any) {
      if (seq === persistSeq.current && snapshot) setPlan(snapshot);
      if (seq === persistSeq.current) Alert.alert(t('common.error'), cause?.message || t('common.error'));
    }
  };
  const updateItemLocal = (itemId: string, patch: any) => {
    setPlan((prev: any) => prev ? { ...prev, items: prev.items.map((it: any) => it.id === itemId ? { ...it, ...patch } : it) } : prev);
  };
  const commitItem = (_itemId: string) => {
    setPlan((prev: any) => {
      if (!prev) return prev;
      void persistItems(prev.items);
      return prev;
    });
  };
  const updateItem = (itemId: string, patch: any) => {
    void persistItems(plan.items.map((it: any) => it.id === itemId ? { ...it, ...patch } : it));
  };
  const removeItem = (itemId: string) => {
    void persistItems(plan.items.filter((it: any) => it.id !== itemId));
  };
  const addItem = async () => {
    if (!newItemLabel.trim()) return;
    const items = [...(plan.items || []), {
      id: `it_${Math.random().toString(36).slice(2, 10)}`,
      label: newItemLabel.trim(),
      amount: parseFloat(newItemAmount) || 0,
      paid: 0, done: false,
    }];
    setNewItemLabel(''); setNewItemAmount('');
    await persistItems(items);
  };
  const deletePlan = () => {
    Alert.alert(t('plans.deleteTitle'), t('plans.deleteMessage'), [
      { text: t('common.cancel'), style: 'cancel' },
      { text: t('common.delete'), style: 'destructive', onPress: async () => {
        try { await api.deletePlan(plan.id); router.back(); }
        catch (cause: any) { Alert.alert(t('common.error'), cause?.message || t('common.error')); }
      } },
    ]);
  };

  return (
    <Screen>
      <SafeAreaView style={{ flex: 1 }} edges={['top', 'bottom']}>
        <KeyboardAwareContainer contentContainerStyle={{ paddingBottom: 100 }}>
          <View style={{ paddingHorizontal: spacing.xl, paddingTop: spacing.md, paddingBottom: spacing.md }}>
            <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' }}>
              <TouchableOpacity testID="plan-back" onPress={() => router.back()} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }} style={{ width: 32, height: 32, borderRadius: 16, backgroundColor: colors.surface3, alignItems: 'center', justifyContent: 'center' }}>
                <Ionicons name="chevron-back" size={18} color={colors.onSurface} />
              </TouchableOpacity>
              <TouchableOpacity testID="plan-delete" onPress={deletePlan} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }} style={{ width: 32, height: 32, borderRadius: 16, backgroundColor: colors.surface3, alignItems: 'center', justifyContent: 'center' }}>
                <Ionicons name="trash-outline" size={16} color={colors.error} />
              </TouchableOpacity>
            </View>
            <View style={{ flexDirection: 'row', alignItems: 'center', gap: spacing.md, marginTop: spacing.lg }}>
              <View style={{ width: 44, height: 44, borderRadius: radius.md, backgroundColor: colors.brandSoft, alignItems: 'center', justifyContent: 'center' }}>
                <Ionicons name={planIcon[plan.kind] || 'compass-outline'} size={22} color={colors.onBrandSoft} />
              </View>
              <View style={{ flex: 1, minWidth: 0 }}>
                <Body muted style={{ textTransform: 'uppercase', letterSpacing: 0.6, fontSize: 11, fontFamily: font.textMedium }}>{planKindLabel(plan.kind)}</Body>
                <H1 numberOfLines={2} style={{ marginTop: 2 }}>{plan.name}</H1>
              </View>
            </View>
            <View style={{ marginTop: spacing.lg }}>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end' }}>
                <View>
                  <Body muted style={{ fontSize: 12 }}>{t('plans.collected')}</Body>
                  <MoneyValue value={totals.paid} currency={cur} style={{ fontFamily: font.textBold, fontSize: 18 }} />
                </View>
                <View style={{ alignItems: 'flex-end' }}>
                  <Body muted style={{ fontSize: 12 }}>{t('plans.target')}</Body>
                  <MoneyValue value={budget} currency={cur} style={{ fontFamily: font.textBold, fontSize: 16 }} />
                </View>
              </View>
              <View style={{ marginTop: spacing.md }}>
                <ProgressBar progress={progress} color={colors.brandPrimary} height={6} />
                <View style={{ flexDirection: 'row', alignItems: 'center', marginTop: 6 }}>
                  <Body muted style={{ fontSize: 12 }}>{Math.round(progress * 100)}% Â· </Body>
                  <MoneyValue value={totals.paid} currency={cur} style={{ color: colors.muted, fontSize: 12 }} />
                  <Body muted style={{ fontSize: 12 }}> / </Body>
                  <MoneyValue value={budget} currency={cur} style={{ color: colors.muted, fontSize: 12 }} />
                </View>
              </View>
            </View>
          </View>

          <View style={{ padding: spacing.xl, gap: spacing.md }}>
            <Card>
              <Label>{t('plans.summary')}</Label>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end', marginTop: spacing.sm }}>
                <View>
                  <Body muted style={{ fontSize: 12 }}>{t('plans.budget')}</Body>
                  <MoneyValue value={budget} currency={cur} style={{ fontFamily: font.displayBold, fontSize: 18 }} />
                </View>
                <View style={{ alignItems: 'flex-end' }}>
                  <Body muted style={{ fontSize: 12 }}>{t('plans.allocated')}</Body>
                  <MoneyValue value={totals.allocated} currency={cur} style={{ fontFamily: font.displayBold, fontSize: 18 }} />
                </View>
              </View>
              <View style={{ flexDirection: 'row', justifyContent: 'space-between', alignItems: 'flex-end', marginTop: spacing.lg, paddingTop: spacing.lg, borderTopWidth: 1, borderTopColor: colors.border }}>
                <View>
                  <Body muted style={{ fontSize: 12 }}>{t('plans.fundsCollected')}</Body>
                  <MoneyValue value={totals.paid} currency={cur} style={{ fontFamily: font.displayBold, fontSize: 18, color: colors.brandPrimary }} />
                </View>
                <Body muted style={{ fontSize: 12 }}>{t('plans.ofBudget', { pct: Math.round(progress * 100) })}</Body>
              </View>
            </Card>

            <H2>{t('plans.checklist')}</H2>
            {(plan.items || []).map((it: any) => (
              <Card key={it.id} style={{ padding: spacing.md }}>
                <View style={{ flexDirection: 'row', alignItems: 'center' }}>
                  <TouchableOpacity testID={`item-toggle-${it.id}`} onPress={() => updateItem(it.id, { done: !it.done })}
                    style={{ width: 26, height: 26, borderRadius: 13, borderWidth: 2, borderColor: it.done ? colors.brandPrimary : colors.borderStrong, alignItems: 'center', justifyContent: 'center', marginRight: spacing.md, backgroundColor: it.done ? colors.brandPrimary : 'transparent' }}>
                    {it.done && <Ionicons name="checkmark" size={16} color={colors.onBrand} />}
                  </TouchableOpacity>
                  <View style={{ flex: 1 }}>
                    <Body style={{ fontFamily: font.textBold, textDecorationLine: it.done ? 'line-through' : 'none' }}>{it.label}</Body>
                    <View style={{ marginTop: 4 }}>
                      <View style={{ flexDirection: 'row', alignItems: 'center' }}><Body muted style={{ fontSize: 12, lineHeight: 16 }}>{t('plans.budget')}  </Body><MoneyValue value={cv(it, 'amount')} currency={cur} style={{ fontFamily: font.textBold, fontSize: 12, lineHeight: 16 }} /></View>
                      <View style={{ flexDirection: 'row', alignItems: 'center' }}><Body muted style={{ fontSize: 12, lineHeight: 16 }}>{t('plans.fundsCollected')}  </Body><MoneyValue value={cv(it, 'paid')} currency={cur} style={{ fontFamily: font.textBold, fontSize: 12, lineHeight: 16, color: colors.brandPrimary }} /></View>
                    </View>
                  </View>
                  <TouchableOpacity onPress={() => removeItem(it.id)} style={{ padding: 4 }}>
                    <Ionicons name="close-circle" size={20} color={colors.muted} />
                  </TouchableOpacity>
                </View>
                <View style={{ marginTop: spacing.sm, gap: spacing.sm }}>
                  <MoneyInput testID={`item-amount-${it.id}`} currency={cur} value={String(it.amount ?? '')} label={t('plans.budget')}
                    onChange={(v) => updateItemLocal(it.id, { amount: parseFloat(v) || 0 })}
                    onEndEditing={() => commitItem(it.id)}
                    style={{ marginBottom: 0 }} />
                  <MoneyInput testID={`item-paid-${it.id}`} currency={cur} value={String(it.paid ?? '')} label={t('plans.fundsCollected')}
                    onChange={(v) => updateItemLocal(it.id, { paid: parseFloat(v) || 0 })}
                    onEndEditing={() => commitItem(it.id)}
                    style={{ marginBottom: 0 }} />
                </View>
              </Card>
            ))}

            <Card>
              <Label>{t('plans.addItem')}</Label>
              <Input testID="new-item-label" placeholder={t('plans.itemPlaceholder')} value={newItemLabel} onChangeText={setNewItemLabel} />
              <Input testID="new-item-amount" placeholder={t('plans.amountOptional')} keyboardType="decimal-pad" value={newItemAmount} onChangeText={setNewItemAmount} />
              <Button testID="add-item-btn" label={t('plans.addChecklistItem')} onPress={addItem} />
            </Card>
          </View>
        </KeyboardAwareContainer>
      </SafeAreaView>
    </Screen>
  );
}

