import React, { useEffect, useState } from 'react';
import { View, ScrollView, TouchableOpacity } from 'react-native';
import { useLocalSearchParams, useRouter } from 'expo-router';

import { useTheme } from '@/src/theme/ThemeProvider';
import { useAuth } from '@/src/auth/AuthProvider';
import { spacing, radius, font, currencySymbol } from '@/src/theme/tokens';
import { Body, Label, Button, Input, Chip } from '@/src/components/ui';
import { useUserCategories } from '@/src/hooks/use-user-categories';
import { useWallets } from '@/src/hooks/use-wallets';
import { DateField } from '@/src/components/DateField';
import { FormLayout } from '@/src/components/FormLayout';
import { MoneyInput } from '@/src/components/MoneyInput';
import { CategorySelector } from '@/src/components/CategorySelector';
import { ReceiptAttachments } from '@/src/components/ReceiptAttachments';
import { SplitEditor } from '@/src/components/SplitEditor';
import { todayLocalISO } from '@/src/utils/dates';
import { invalidateTransactionsCache } from '@/src/hooks/use-transactions';
import { invalidateWalletsCache } from '@/src/hooks/use-wallets';
import { api } from '@/src/api/client';
import { useI18n } from '@/src/lib/I18nProvider';

// Edit an existing transaction. The list screen (transactions.tsx) passes the
// transaction's fields in as route params, so we don't need a dedicated
// GET /transactions/{id} endpoint just to prefill this form.
export default function EditTransaction() {
  const { colors } = useTheme();
  const { user } = useAuth();
  const { t } = useI18n();
  const router = useRouter();
  const { getOptions, isKnown } = useUserCategories();
  const params = useLocalSearchParams<{
    id: string;
    wallet_id?: string;
    to_wallet_id?: string;
    type?: string;
    amount?: string;
    converted_amount?: string;
    category?: string;
    merchant?: string;
    note?: string;
    date?: string;
  }>();

  const [type, setType] = useState<'income' | 'expense' | 'transfer'>((params.type as any) || 'expense');
  const [amount, setAmount] = useState(params.converted_amount ? String(params.converted_amount) : (params.amount ? String(params.amount) : ''));
  const [category, setCategory] = useState(params.category || 'Food');
  const [merchant, setMerchant] = useState(params.merchant || '');
  const [note, setNote] = useState(params.note || '');
  const { wallets, loading: walletsLoading, error: walletsError, refresh: refreshWallets } = useWallets();
  const [walletId, setWalletId] = useState(params.wallet_id || '');
  const [toWalletId, setToWalletId] = useState(params.to_wallet_id || '');
  const [date, setDate] = useState(params.date || todayLocalISO());
  const [err, setErr] = useState('');
  const [loading, setLoading] = useState(false);
  // Save is confirmed before navigating away so failures surface in place.

  // Split awareness: the list passes one part's params, but the whole group
  // must be editable as a unit. If the API confirms a group, the form switches
  // to split mode â€” category/amount/wallet/type become read-only and a group
  // editor takes over (the backend enforces the same rules).
  const [splitInfo, setSplitInfo] = useState<{ total: number } | null>(null);
  const [splitParts, setSplitParts] = useState<{ key: string; category: string; amount: string }[]>([]);
  const [splitSaveErr, setSplitSaveErr] = useState('');
  // A failed split lookup must never masquerade as "not a split": on a real
  // split the single-transaction form looks accepted while the backend
  // silently drops its amount/category changes. Status drives the UI.
  const [splitStatus, setSplitStatus] = useState<'unknown' | 'single' | 'split' | 'error'>('unknown');
  const [splitFetchNonce, setSplitFetchNonce] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setSplitStatus('unknown');
    void (async () => {
      try {
        const result: any = await api.transactionSplits(params.id);
        if (cancelled) return;
        if (!result?.parts?.length) { setSplitStatus('single'); return; }
        setSplitInfo({ total: Number(result.split_total) || 0 });
        setSplitParts(result.parts.map((part: any, index: number) => ({
          key: 'sp' + index,
          category: part.category,
          amount: String(part.amount),
        })));
        setSplitStatus('split');
      } catch (cause: any) {
        if (cancelled) return;
        // 400 "Transaction is not part of a split" is the backend's
        // definitive answer; anything else is an unknown state.
        if (cause?.status === 400) setSplitStatus('single');
        else setSplitStatus('error');
      }
    })();
    return () => { cancelled = true; };
  }, [params.id, splitFetchNonce]);

  const saveSplits = async () => {
    if (!splitInfo) return;
    setSplitSaveErr('');
    const parts = splitParts.map((part) => ({
      category: part.category,
      amount: parseFloat(part.amount) || 0,
    }));
    if (parts.length < 2) {
      setSplitSaveErr(t('split.needsTwo'));
      return;
    }
    if (parts.some((part) => !Number.isFinite(part.amount) || part.amount <= 0)) {
      setSplitSaveErr(t('split.mustBalance'));
      return;
    }
    const sum = Math.round(parts.reduce((a, p) => a + p.amount, 0) * 100) / 100;
    const target = Math.round(Number(splitInfo.total) * 100) / 100;
    if (sum !== target) {
      setSplitSaveErr(t('split.mustBalance'));
      return;
    }
    setLoading(true);
    try {
      // Stage 1: metadata. Date, merchant and note render editable in split
      // mode and the backend permits exactly those keys on split parts via
      // the single PATCH â€” previously this save path dropped them silently.
      const meta: Record<string, unknown> = {};
      if (merchant !== (params.merchant || '')) meta.merchant = merchant;
      if (note !== (params.note || '')) meta.note = note;
      if (date !== (params.date || todayLocalISO())) meta.date = date;
      if (Object.keys(meta).length > 0) {
        await api.updateTransaction(params.id, meta);
      }
      // Stage 2: the group relabel (per-part category + amount).
      await api.updateTransactionSplits(params.id, parts);
      invalidateTransactionsCache();
      router.back();
    } catch (cause: any) {
      setSplitSaveErr(cause?.message || t('common.error'));
      setLoading(false);
    }
  };

  const submit = async () => {
    if (loading) return;
    // Split status must be settled before any save: an unresolved lookup
    // could route a real split through the single-transaction PATCH, whose
    // amount/category changes are silently discarded server-side.
    if (splitStatus === 'error' || splitStatus === 'unknown') { setSplitSaveErr(t('split.statusUnknown')); return; }
    if (splitStatus === 'split') { await saveSplits(); return; }
    setErr('');
    const amt = parseFloat(amount);
    if (!amt || amt <= 0) { setErr(t('transaction.validation.amount')); return; }
    if (!walletId) { setErr(t('transaction.validation.wallet')); return; }
    if (type === 'transfer' && (!toWalletId || toWalletId === walletId)) { setErr(t('transaction.validation.toWallet')); return; }
    setLoading(true);
    try {
      await api.updateTransaction(params.id, {
        wallet_id: walletId,
        to_wallet_id: type === 'transfer' ? toWalletId : undefined,
        type, amount: amt, category, merchant, note, date: date || undefined,
      });
      invalidateTransactionsCache();
      router.back();
    } catch (cause: any) {
      setErr(cause?.message || t('common.error'));
    } finally {
      setLoading(false);
    }
  };

  const cur = user?.currency || 'USD';

  return (
    <FormLayout title={t('transaction.edit.title')} onBack={() => router.back()}>
      {/* Type selector */}
            {splitStatus === 'single' && <View style={{ flexDirection: 'row', backgroundColor: colors.surface2, borderRadius: radius.md, padding: 4, marginBottom: spacing.xl }}>
              {(['expense', 'income', 'transfer'] as const).map((txType) => (
                <TouchableOpacity
                  key={txType}
                  testID={`edit-type-${txType}`}
                  onPress={() => {
                    setType(txType);
                    if (txType !== 'transfer' && !isKnown(txType, category)) setCategory(getOptions(txType)[0]);
                  }}
                  style={{
                    flex: 1,
                    paddingVertical: 10,
                    borderRadius: radius.md,
                    alignItems: 'center',
                    backgroundColor: type === txType
                      ? (txType === 'income' ? colors.success : txType === 'expense' ? colors.error : colors.brandPrimary)
                      : 'transparent',
                  }}
                >
                  <Body style={{
                    color: type === txType ? '#fff' : colors.onSurface2,
                    fontFamily: font.textBold,
                    textTransform: 'capitalize',
                  }}>{t(`transaction.type.${txType}`)}</Body>
                </TouchableOpacity>
              ))}
            </View>}

            {/* Amount â€” hidden in split mode; the total is fixed by the group
                and per-part amounts are edited in the SplitEditor below. */}
            {splitStatus === 'single' && (
            <View style={{ alignSelf: 'stretch', marginBottom: spacing.xl }}>
              <MoneyInput
                testID="edit-tx-amount"
                label={t('transaction.amount')}
                variant="hero"
                currency={cur}
                symbol={currencySymbol(cur)}
                value={amount}
                onChange={setAmount}
                placeholder="0"
              />
            </View>
            )}

            {/* Date */}
            <DateField testID="edit-tx-date" label={t('transaction.date')} value={date} onChange={setDate} />

            {/* Category â€” hidden in split mode; per-part categories live in
                the SplitEditor. */}
            {splitStatus === 'single' && <CategorySelector type={type} value={category} onChange={setCategory} testID="edit-tx" />}

            {/* Merchant */}
            <Input testID="edit-tx-merchant" label={t('transaction.merchant.label')} value={merchant} onChangeText={setMerchant} placeholder={t('transaction.merchant.placeholder')} />

            {/* Wallet â€” hidden in split mode; the group's wallet is fixed and
                the backend rejects wallet changes on split parts. */}
            {splitStatus === 'single' && (
            <>
            <Label style={{ marginTop: spacing.md }}>{t(type === 'transfer' ? 'transaction.wallet.from' : 'transaction.wallet')}</Label>
            {walletsLoading ? (
              <View style={{ paddingVertical: spacing.md, alignItems: 'center' }}>
                <Body muted>{t('transaction.loadingWallets')}</Body>
              </View>
            ) : walletsError ? (
              <View style={{ paddingVertical: spacing.md, gap: spacing.sm }}>
                <Body style={{ color: colors.error }}>{walletsError}</Body>
                <Button label={t('common.retry')} onPress={refreshWallets} />
              </View>
            ) : wallets.length === 0 ? (
              <View style={{ paddingVertical: spacing.md }}>
                <Body muted>{t('transaction.noWallets')}</Body>
              </View>
            ) : (
              <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0 }} contentContainerStyle={{ gap: spacing.sm, paddingVertical: spacing.md, alignItems: 'center' }}>
                {wallets.map((w) => (
                  <Chip key={w.id} testID={`edit-wallet-from-${w.id}`} label={w.name} active={walletId === w.id} onPress={() => setWalletId(w.id)} />
                ))}
              </ScrollView>
            )}
            </>
            )}

            {type === 'transfer' && !splitInfo && (
              <>
                <Label style={{ marginTop: spacing.md }}>{t('transaction.wallet.to')}</Label>
                {walletsLoading ? (
                  <View style={{ paddingVertical: spacing.md, alignItems: 'center' }}>
                    <Body muted>{t('transaction.loadingWallets')}</Body>
                  </View>
                ) : walletsError ? (
                  <View style={{ paddingVertical: spacing.md, gap: spacing.sm }}>
                    <Body style={{ color: colors.error }}>{walletsError}</Body>
                    <Button label={t('common.retry')} onPress={refreshWallets} />
                  </View>
                ) : wallets.length === 0 ? (
                  <View style={{ paddingVertical: spacing.md }}>
                    <Body muted>{t('transaction.noWallets')}</Body>
                  </View>
                ) : (
                  <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ flexGrow: 0 }} contentContainerStyle={{ gap: spacing.sm, paddingVertical: spacing.md, alignItems: 'center' }}>
                    {wallets.map((w) => (
                      <Chip key={w.id} testID={`edit-wallet-to-${w.id}`} label={w.name} active={toWalletId === w.id} onPress={() => setToWalletId(w.id)} />
                    ))}
                  </ScrollView>
                )}
              </>
            )}

            <Input testID="edit-tx-note" label={t('transaction.note.label')} value={note} onChangeText={setNote} placeholder={t('transaction.note.placeholder')} />

            {/* Receipts need a persisted id, so they attach here rather than on
                the create form (which is optimistic and has a temporary id). */}
            {params.id ? <ReceiptAttachments transactionId={params.id} /> : null}

            {splitInfo ? (
              <SplitEditor
                parts={splitParts}
                onChange={setSplitParts}
                total={splitInfo.total}
                currency={cur}
              />
            ) : null}

            {splitStatus === 'error' && (
              <View style={{ marginBottom: spacing.md, gap: spacing.sm }}>
                <Body style={{ color: colors.error }}>{t('split.fetchFailed')}</Body>
                <View style={{ flexDirection: 'row', gap: spacing.md }}>
                  <View style={{ flex: 1 }}>
                    <Button testID="split-retry-fetch" variant="secondary" label={t('common.retry')} onPress={() => setSplitFetchNonce((n) => n + 1)} />
                  </View>
                  <View style={{ flex: 1 }}>
                    <Button testID="split-edit-as-single" variant="secondary" label={t('split.editAsSingle')} onPress={() => setSplitStatus('single')} />
                  </View>
                </View>
              </View>
            )}

            {!!splitSaveErr && <Body style={{ color: colors.error, marginBottom: spacing.md }}>{splitSaveErr}</Body>}
            {!!err && <Body style={{ color: colors.error, marginBottom: spacing.md }}>{err}</Body>}

            <Button
              testID="edit-tx-save"
              label={splitInfo ? t('split.saveGroup') : t('transaction.saveChanges')}
              onPress={submit}
              loading={loading}
              // An unresolved split lookup must not be savable: saving now
              // could route a real split through the single PATCH, whose
              // amount/category changes are silently discarded server-side.
              disabled={splitStatus === 'unknown' || splitStatus === 'error'}
              style={{ marginTop: spacing.md }}
            />
    </FormLayout>
  );
}
