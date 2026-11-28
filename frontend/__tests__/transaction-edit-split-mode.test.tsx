import React from 'react';
import { render, waitFor, fireEvent } from '@testing-library/react-native';

// The edit screen reads route params, wallets, transactions, auth and i18n.
// Everything is mocked to keep this hermetic — the single behaviour under
// test is which controls the screen shows in split mode vs single mode.

jest.mock('@/src/api/client', () => ({
  api: {
    transactionSplits: jest.fn(),
    updateTransactionSplits: jest.fn(),
  },
  invalidateCache: jest.fn(),
}));
const mockApi: any = require('@/src/api/client').api;

jest.mock('@/src/hooks/use-transactions', () => ({
  useTransactions: () => ({ edit: jest.fn() }),
  invalidateTransactionsCache: jest.fn(),
}));

jest.mock('@/src/hooks/use-wallets', () => ({
  useWallets: () => ({
    wallets: [{ id: 'w1', name: 'BCA', currency: 'IDR' }],
    loading: false,
    error: null,
    refresh: jest.fn(),
  }),
}));

jest.mock('@/src/hooks/use-user-categories', () => ({
  useUserCategories: () => ({
    getOptions: () => ['Food', 'Transport', 'Other'],
    isKnown: (type: string, category: string) => ['Food', 'Transport', 'Other'].includes(category),
  }),
}));

jest.mock('@/src/auth/AuthProvider', () => ({
  useAuth: () => ({ user: { currency: 'IDR' } }),
}));

jest.mock('@/src/lib/I18nProvider', () => ({
  useI18n: () => ({ t: (key: string, vars?: any) => {
    if (vars && 'sum' in vars) return `allocated ${vars.sum} / ${vars.total}`;
    if (vars && 'amount' in vars) return `remaining ${vars.amount}`;
    return key;
  } }),
}));

jest.mock('@/src/theme/ThemeProvider', () => ({
  useTheme: () => ({
    colors: {
      surface2: '#FFFFFF', onSurface: '#111111', onSurface2: '#111111', brandPrimary: '#287565',
      success: '#247A57', error: '#B64A4A', brandSoft: '#E2F0EA', onBrandSoft: '#164B43',
      border: '#E0E6DF', muted: '#70807A', warning: '#B45309', surface: '#FAFAFA',
    },
  }),
}));

jest.mock('@/src/theme/tokens', () => ({
  spacing: { xs: 4, sm: 8, md: 12, lg: 16, xl: 24 },
  radius: { sm: 6, md: 12, lg: 20 },
  font: {
    text: 'Inter-Regular', textMedium: 'Inter-Medium', textBold: 'Inter-Bold',
    displayBold: 'Inter-Bold', display: 'Inter-Bold',
    sizes: { xs: 11, sm: 12, base: 14, lg: 16, xl: 20, '2xl': 24 },
  },
  currencySymbol: (c: string) => (c === 'IDR' ? 'Rp' : '$'),
  formatMoney: (n: number, c: string) => (c === 'IDR' ? `Rp${n}` : `$${n}`),
  scale: (n: number) => n,
}));

// UI primitives render plain text so tests can observe labels without the
// real styling machinery.
jest.mock('@/src/components/ui', () => {
  const React = require('react');
  const { Text, TouchableOpacity, View, TextInput } = require('react-native');
  const P = (props: any) => <Text {...props}>{props.children}</Text>;
  return {
    Body: P, Label: P, Title: P, Caption: P, Muted: P,
    Button: (props: any) => (
      <TouchableOpacity
        testID={props.testID}
        onPress={props.onPress}
        disabled={props.disabled ?? props.loading}
        accessibilityState={{ disabled: !!(props.disabled ?? props.loading) }}>
        <Text>{props.label}</Text>
      </TouchableOpacity>
    ),
    Input: (props: any) => (
      <View>
        <Text>{props.label}</Text>
        <TextInput testID={props.testID} value={props.value} onChangeText={props.onChangeText} placeholder={props.placeholder} />
      </View>
    ),
    Chip: (props: any) => (
      <TouchableOpacity testID={props.testID} onPress={props.onPress}>
        <Text>{props.label}</Text>
      </TouchableOpacity>
    ),
  };
});

// Heavy leaf components are stubbed so the test only observes the screen's
// own conditional rendering.
jest.mock('@/src/components/DateField', () => ({
  DateField: ({ testID }: any) => {
    const { View } = require('react-native');
    return <View testID={testID} />;
  },
}));
jest.mock('@/src/components/MoneyInput', () => ({
  MoneyInput: ({ testID }: any) => {
    const { View } = require('react-native');
    return <View testID={testID} />;
  },
}));
jest.mock('@/src/components/CategorySelector', () => ({
  CategorySelector: ({ testID }: any) => {
    const { View } = require('react-native');
    return <View testID={testID} />;
  },
}));
jest.mock('@/src/components/ReceiptAttachments', () => ({
  ReceiptAttachments: ({ transactionId }: any) => {
    const { View } = require('react-native');
    return <View testID="receipts" />;
  },
}));
jest.mock('@/src/components/FormLayout', () => ({
  FormLayout: ({ children, title }: any) => {
    const { View } = require('react-native');
    return <View testID="form">{children}</View>;
  },
}));

import EditTransaction from '@/app/transaction/[id]';

jest.mock('expo-router', () => ({
  useLocalSearchParams: () => ({ id: 'tx1', type: 'expense', amount: '100000', category: 'Food', wallet_id: 'w1' }),
  useRouter: () => ({ back: jest.fn(), push: jest.fn() }),
}));

describe('EditTransaction split mode', () => {
  beforeEach(() => jest.clearAllMocks());

  it('hides amount/category/wallet controls and shows the SplitEditor for a split', async () => {
    mockApi.transactionSplits.mockResolvedValue({
      split_total: 100000,
      parts: [
        { id: 'p1', category: 'Food', amount: 60000, split_index: 0 },
        { id: 'p2', category: 'Transport', amount: 40000, split_index: 1 },
      ],
    });

    const { getByTestId, queryByTestId } = render(<EditTransaction />);

    await waitFor(() => expect(getByTestId('split-editor')).toBeTruthy());

    // Hidden: the backend rejects these on split parts (400).
    expect(queryByTestId('edit-tx-amount')).toBeNull();
    expect(queryByTestId('edit-tx')).toBeNull();
    expect(queryByTestId('edit-wallet-from-w1')).toBeNull();

    // Visible: still editable per the backend (merchant, note, date, receipts).
    expect(getByTestId('edit-tx-date')).toBeTruthy();
    expect(getByTestId('edit-tx-merchant')).toBeTruthy();
    expect(getByTestId('edit-tx-note')).toBeTruthy();
    expect(getByTestId('receipts')).toBeTruthy();

    // The group editor replaces the single-category form.
    expect(getByTestId('split-part-0')).toBeTruthy();
    expect(getByTestId('split-part-1')).toBeTruthy();
  });

  it('shows the normal single-transaction form when the backend confirms not-a-split', async () => {
    // The backend's definitive answer is a 400 "not part of a split".
    mockApi.transactionSplits.mockRejectedValue({ status: 400, message: 'Transaction is not part of a split' });

    const { getByTestId, queryByTestId } = render(<EditTransaction />);

    await waitFor(() => expect(getByTestId('edit-tx-amount')).toBeTruthy());

    expect(getByTestId('edit-tx')).toBeTruthy();
    expect(getByTestId('edit-wallet-from-w1')).toBeTruthy();
    expect(queryByTestId('split-editor')).toBeNull();
  });

  it('shows an explicit error state with retry when the split lookup fails', async () => {
    // A network failure must NOT look like "not a split": the save button
    // stays gated until the user retries or explicitly chooses single mode.
    mockApi.transactionSplits.mockRejectedValue(new Error('Network failure'));

    const { getByTestId, queryByTestId } = render(<EditTransaction />);

    await waitFor(() => expect(getByTestId('split-retry-fetch')).toBeTruthy());

    expect(queryByTestId('edit-tx-amount')).toBeNull();
    expect(queryByTestId('split-editor')).toBeNull();
    // Save is disabled in the unresolved state.
    expect(getByTestId('edit-tx-save').props.accessibilityState.disabled).toBe(true);

    // Choosing single mode explicitly unlocks the normal form.
    fireEvent.press(getByTestId('split-edit-as-single'));
    await waitFor(() => expect(getByTestId('edit-tx-amount')).toBeTruthy());
    expect(getByTestId('edit-tx-save').props.accessibilityState.disabled).toBe(false);
  });

  it('routes the save through the group endpoint in split mode', async () => {
    mockApi.transactionSplits.mockResolvedValue({
      split_total: 100000,
      parts: [
        { id: 'p1', category: 'Food', amount: 60000, split_index: 0 },
        { id: 'p2', category: 'Transport', amount: 40000, split_index: 1 },
      ],
    });
    mockApi.updateTransactionSplits.mockResolvedValue({ parts: [] });

    const { getByTestId } = render(<EditTransaction />);
    await waitFor(() => expect(getByTestId('split-editor')).toBeTruthy());

    fireEvent.press(getByTestId('edit-tx-save'));
    await waitFor(() => expect(mockApi.updateTransactionSplits).toHaveBeenCalledTimes(1));
    // The group save sends category+amount per part and nothing else.
    expect(mockApi.updateTransactionSplits).toHaveBeenCalledWith(
      'tx1',
      [{ category: 'Food', amount: 60000 }, { category: 'Transport', amount: 40000 }],
    );
  });
});
