import React, { useCallback, useEffect, useRef, useState } from 'react';
import { View, ScrollView, TextInput, TouchableOpacity, KeyboardAvoidingView, Platform, StyleSheet, Animated, Alert } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import { useFocusEffect } from 'expo-router';

import { useTheme } from '@/src/theme/ThemeProvider';
import { useAuth } from '@/src/auth/AuthProvider';
import { spacing, radius, font } from '@/src/theme/tokens';
import { api, getToken, BASE_URL } from '@/src/api/client';
import { Screen, H1, H2, Body, Button } from '@/src/components/ui';
import { CoachMarkdown } from '@/src/components/CoachMarkdown';
import { useI18n } from '@/src/lib/I18nProvider';

type Msg = { id: string; role: 'user' | 'assistant'; text: string; pending?: boolean; partial?: boolean };
type Session = { session_id: string; title: string; message_count: number; last_at?: string };

// A new conversation gets a fresh id. Previously this was the literal
// 'default', so every user had exactly one thread forever and "clear" only
// wiped local state — the history came straight back on the next focus.
function newSessionId(): string {
  return `s_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
}

// Parses one or more "data: {...}" SSE lines out of a raw text blob and
// concatenates every delta it finds. Ignores [DONE] and malformed lines
// instead of letting them leak into the chat as literal text.
function extractDeltasFromSSE(raw: string): { text: string; error?: string } {
  let acc = '';
  let error: string | undefined;
  for (const line of raw.split('\n')) {
    const trimmed = line.trim();
    if (!trimmed.startsWith('data:')) continue;
    const payload = trimmed.slice(5).trim();
    if (!payload || payload === '[DONE]') continue;
    try {
      const ev = JSON.parse(payload);
      if (typeof ev.delta === 'string') acc += ev.delta;
      else if (typeof ev.error === 'string') error = ev.error;
    } catch {
      // not a JSON event line — ignore rather than dumping it into the chat
    }
  }
  return { text: acc, error };
}

export default function Coach() {
  const { colors } = useTheme();
  const { user } = useAuth();
  const { t } = useI18n();
  const [messages, setMessages] = useState<Msg[]>([]);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [sessionId, setSessionId] = useState<string>(() => newSessionId());
  const [showSessions, setShowSessions] = useState(false);
  const [historyError, setHistoryError] = useState('');
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const scrollRef = useRef<ScrollView>(null);
  // Last message handed to send(), kept so a failed or partial turn can be
  // resent with one tap instead of retyping it (input clears before send).
  const lastSentRef = useRef('');

  const loadHistory = useCallback(async () => {
    setHistoryError('');
    try {
      const r = await api.coachHistory(sessionId);
      const loaded = (r.messages || []).map((m: any) => ({ id: m.id, role: m.role, text: m.text }));
      setMessages(loaded);
      // A brand-new session has no stored messages yet; don't clobber the
      // optimistic thread the user is mid-way through.
      return loaded;
    } catch (cause) {
      console.error('[Coach] failed to load history', cause);
      setHistoryError(t('coach.historyError'));
      return null;
    }
  }, [sessionId, t]);

  const loadSessions = useCallback(async () => {
    try {
      const r = await api.coachSessions();
      setSessions(r.sessions || []);
    } catch {
      setSessions([]);
    }
  }, []);

  useFocusEffect(useCallback(() => {
    void loadHistory();
    void loadSessions();
  }, [loadHistory, loadSessions]));

  const startNewSession = () => {
    setSessionId(newSessionId());
    setMessages([]);
    setShowSessions(false);
    setHistoryError('');
  };

  const openSession = (id: string) => {
    setSessionId(id);
    setMessages([]);
    setShowSessions(false);
    setHistoryError('');
  };

  const deleteSession = (id: string) => {
    Alert.alert(t('coach.deleteTitle'), t('coach.deleteMessage'), [
      { text: t('common.cancel'), style: 'cancel' },
      {
        text: t('common.delete'),
        style: 'destructive',
        onPress: async () => {
          try {
            await api.deleteCoachSession(id);
            setSessions((prev) => prev.filter((s) => s.session_id !== id));
            if (id === sessionId) startNewSession();
          } catch (cause: any) {
            Alert.alert(t('common.error'), cause?.message || t('coach.deleteFailed'));
          }
        },
      },
    ]);
  };

  useEffect(() => {
    setTimeout(() => scrollRef.current?.scrollToEnd({ animated: true }), 100);
  }, [messages.length]);

  const send = async (text?: string) => {
    const msg = (text ?? input).trim();
    if (!msg || sending) return;
    setInput('');
    setSending(true);
    lastSentRef.current = msg;

    const userMsg: Msg = { id: `u${Date.now()}`, role: 'user', text: msg };
    const aiMsgId = `a${Date.now()}`;
    setMessages((m) => [...m, userMsg, { id: aiMsgId, role: 'assistant', text: '', pending: true }]);

    try {
      const token = await getToken();
      const res = await fetch(`${BASE_URL}/api/coach/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: `Bearer ${token}`,
          Accept: 'text/event-stream',
        },
        body: JSON.stringify({ session_id: sessionId, message: msg }),
      });

      if (!res.ok) {
        const errTxt = await res.text().catch(() => '');
        let detail = errTxt;
        try { detail = JSON.parse(errTxt).detail || errTxt; } catch {}
        throw new Error(detail || `HTTP ${res.status}`);
      }

      // Try real progressive streaming first (works on iOS/most Android + web).
      // @ts-ignore - React Native's fetch types don't always expose a body reader
      const reader = res.body?.getReader?.();
      if (reader) {
        const decoder = new TextDecoder();
        let buffer = '';
        let acc = '';
        let streamErr: string | undefined;
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const parts = buffer.split('\n\n');
          buffer = parts.pop() || '';
          for (const chunk of parts) {
            const { text, error } = extractDeltasFromSSE(chunk);
            if (error) streamErr = error;
            if (text) {
              acc += text;
              setMessages((m) => m.map((mm) => mm.id === aiMsgId ? { ...mm, text: acc, pending: false } : mm));
            }
          }
        }
        if (!acc && streamErr) throw new Error(streamErr);
        if (acc && streamErr) {
          // A mid-stream failure leaves a half-answer that must not read as
          // complete: flag it and offer a one-tap resend.
          setMessages((m) => m.map((mm) => mm.id === aiMsgId ? { ...mm, pending: false, partial: true } : mm));
          return;
        }
        if (!acc) {
          setMessages((m) => m.map((mm) => mm.id === aiMsgId ? { ...mm, text: t('coach.emptyResponse'), pending: false } : mm));
        }
        return;
      }

      // Fallback: environment doesn't support streamed reads — read the whole
      // body at once and parse out every "data:" event from it.
      const rawText = await res.text().catch(() => '');
      const { text, error } = extractDeltasFromSSE(rawText);
      if (text) {
        setMessages((m) => m.map((mm) => mm.id === aiMsgId ? { ...mm, text, pending: false } : mm));
      } else {
        throw new Error(error || t('coach.emptyResponse'));
      }
    } catch {
      setMessages((m) => m.map((mm) => mm.id === aiMsgId ? { ...mm, text: t('coach.error'), pending: false } : mm));
    } finally {
      setSending(false);
      // A new conversation only gets persisted once the first message lands,
      // so refresh the list so it appears in history.
      void loadSessions();
    }
  };

  return (
    <Screen>
      <SafeAreaView style={{ flex: 1 }} edges={['top']}>
        <KeyboardAvoidingView
          style={{ flex: 1 }}
          behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
          keyboardVerticalOffset={Platform.OS === 'ios' ? 90 : 0}
        >
          <View style={{ paddingHorizontal: spacing.xl, paddingTop: spacing.md, paddingBottom: spacing.sm }}>
            <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' }}>
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: spacing.md }}>
                <View style={{ width: 40, height: 40, borderRadius: 12, backgroundColor: colors.brandPrimary, alignItems: 'center', justifyContent: 'center' }}>
                  <Ionicons name="sparkles" size={20} color={colors.onBrand} />
                </View>
                <View>
                  <H2>{t('ai.coach')}</H2>
                  <Body muted style={{ fontSize: 12 }}>{t('coach.subtitle')}</Body>
                </View>
              </View>
              <View style={{ flexDirection: 'row', alignItems: 'center', gap: spacing.sm }}>
                <TouchableOpacity testID="coach-sessions-btn" accessibilityRole="button" accessibilityLabel={t('coach.sessions')} onPress={() => setShowSessions((v) => !v)}
                  style={{ width: 36, height: 36, borderRadius: 18, backgroundColor: colors.surface3, alignItems: 'center', justifyContent: 'center' }}>
                  <Ionicons name="chatbubbles-outline" size={16} color={colors.muted} />
                </TouchableOpacity>
                <TouchableOpacity testID="coach-new" accessibilityRole="button" accessibilityLabel={t('coach.newChat')} onPress={startNewSession}
                  style={{ width: 36, height: 36, borderRadius: 18, backgroundColor: colors.brandPrimary, alignItems: 'center', justifyContent: 'center' }}>
                  <Ionicons name="add" size={18} color={colors.onBrand} />
                </TouchableOpacity>
                {messages.length > 0 && (
                  <TouchableOpacity testID="coach-clear" accessibilityRole="button" accessibilityLabel={t('coach.clear')} onPress={startNewSession}
                    style={{ width: 36, height: 36, borderRadius: 18, backgroundColor: colors.surface3, alignItems: 'center', justifyContent: 'center' }}>
                    <Ionicons name="trash-outline" size={16} color={colors.muted} />
                  </TouchableOpacity>
                )}
              </View>
            </View>

            {showSessions && (
              <View testID="coach-sessions-panel" style={{ marginTop: spacing.md, gap: spacing.xs, borderRadius: radius.lg, backgroundColor: colors.surface2, padding: spacing.sm }}>
                {sessions.length === 0 ? (
                  <Body muted style={{ fontSize: 12, padding: spacing.sm }}>{t('coach.noSessions')}</Body>
                ) : sessions.map((s) => (
                  <View key={s.session_id} style={{ flexDirection: 'row', alignItems: 'center', gap: spacing.sm }}>
                    <TouchableOpacity
                      testID={`coach-session-${s.session_id}`}
                      accessibilityRole="button"
                      accessibilityLabel={s.title || t('coach.untitled')}
                      onPress={() => openSession(s.session_id)}
                      style={{ flex: 1, padding: spacing.sm, borderRadius: radius.md, backgroundColor: s.session_id === sessionId ? colors.surface3 : 'transparent' }}
                    >
                      <Body numberOfLines={1} style={{ fontSize: 13, fontFamily: s.session_id === sessionId ? font.textBold : font.text }}>
                        {s.title || t('coach.untitled')}
                      </Body>
                      <Body muted style={{ fontSize: 11, marginTop: 2 }}>{t('coach.messageCount', { count: s.message_count })}</Body>
                    </TouchableOpacity>
                    <TouchableOpacity
                      testID={`coach-session-delete-${s.session_id}`}
                      accessibilityRole="button"
                      accessibilityLabel={t('common.delete')}
                      hitSlop={8}
                      onPress={() => deleteSession(s.session_id)}
                      style={{ padding: spacing.sm }}
                    >
                      <Ionicons name="trash-outline" size={14} color={colors.muted} />
                    </TouchableOpacity>
                  </View>
                ))}
              </View>
            )}
          </View>

          <ScrollView
            ref={scrollRef}
            style={{ flex: 1 }}
            contentContainerStyle={{ padding: spacing.xl, paddingBottom: spacing.xxxl }}
            keyboardShouldPersistTaps="handled"
          >
            {!!historyError && <View style={{ gap: spacing.md }}><Body style={{ color: colors.error }}>{historyError}</Body><Button label={t('common.retry')} onPress={loadHistory} /></View>}
            {!historyError && messages.length === 0 && (
              <View style={{ paddingVertical: spacing.xl }}>
                <H1 style={{ marginBottom: spacing.md }}>{t('coach.greeting', { name: user?.name?.split(' ')[0] || t('coach.greetingFallback') })}</H1>
                <Body muted style={{ marginBottom: spacing.lg }}>
                  {t('coach.intro')}
                </Body>
                <TouchableOpacity testID="coach-quick-summary" onPress={() => send(t('coach.quickPrompt'))}
                  style={{ flexDirection: 'row', alignItems: 'center', gap: spacing.sm, backgroundColor: colors.brandPrimary + '1A', borderRadius: radius.lg, padding: spacing.md, marginBottom: spacing.lg, borderWidth: 1, borderColor: colors.brandPrimary + '44' }}>
                  <View style={{ width: 32, height: 32, borderRadius: 16, backgroundColor: colors.brandPrimary, alignItems: 'center', justifyContent: 'center' }}>
                    <Ionicons name="stats-chart" size={16} color={colors.onBrand} />
                  </View>
                  <Body style={{ flex: 1, fontFamily: font.textBold, color: colors.brandPrimary }}>{t('ai.quick.summary')}</Body>
                  <Ionicons name="chevron-forward" size={16} color={colors.brandPrimary} />
                </TouchableOpacity>
                <View style={{ gap: spacing.sm }}>
                  {['coach.suggestion.save', 'coach.suggestion.food', 'coach.suggestion.debt', 'coach.suggestion.plan'].map((key) => {
                    const s = t(key);
                    return (
                    <TouchableOpacity key={s} testID={`coach-suggest-${s.slice(0, 10)}`} onPress={() => send(s)}
                      style={{ padding: spacing.md, borderRadius: radius.lg, borderWidth: 1, borderColor: colors.border, backgroundColor: colors.surface2 }}>
                      <Body>{s}</Body>
                    </TouchableOpacity>
                    );
                  })}
                </View>
              </View>
            )}

            {messages.map((m) => (
              <View key={m.id} style={{ marginBottom: spacing.md, alignItems: m.role === 'user' ? 'flex-end' : 'flex-start' }}>
                <View style={{
                  maxWidth: '85%',
                  backgroundColor: m.role === 'user' ? colors.brandPrimary : colors.surface2,
                  paddingHorizontal: spacing.md, paddingVertical: 10,
                  borderRadius: radius.lg,
                  borderTopRightRadius: m.role === 'user' ? 6 : radius.lg,
                  borderTopLeftRadius: m.role === 'user' ? radius.lg : 6,
                  borderWidth: m.role === 'assistant' ? 1 : 0,
                  borderColor: colors.border,
                }}>
                  {m.pending && !m.text ? (
                    <TypingDots color={colors.brandPrimary} />
                  ) : m.role === 'assistant' ? (
                    <>
                      <CoachMarkdown isUser={false}>{m.text}</CoachMarkdown>
                      {m.partial && (
                        <TouchableOpacity
                          testID="coach-resend"
                          accessibilityRole="button"
                          accessibilityLabel={t('coach.resend')}
                          onPress={() => { if (lastSentRef.current) void send(lastSentRef.current); }}
                          style={{ marginTop: spacing.sm, alignSelf: 'flex-start', paddingVertical: 4, paddingHorizontal: 8, borderRadius: 8, backgroundColor: colors.surface3 }}>
                          <Body style={{ fontSize: 12, color: colors.brandPrimary, fontFamily: font.textBold }}>
                            {t('coach.partialHint')}
                          </Body>
                        </TouchableOpacity>
                      )}
                    </>
                  ) : (
                    <Body style={{ color: colors.onBrand, lineHeight: 20 }}>{m.text}</Body>
                  )}
                </View>
              </View>
            ))}
          </ScrollView>

          <View style={[styles.inputBar, { backgroundColor: colors.surface2, borderTopColor: colors.border }]}>
            <TextInput
              testID="coach-input"
              value={input}
              onChangeText={setInput}
              placeholder={t('coach.placeholder')}
              placeholderTextColor={colors.muted}
              editable={!sending}
              style={{ flex: 1, color: colors.onSurface, fontFamily: font.text, fontSize: 15, paddingVertical: 8 }}
              onSubmitEditing={() => send()}
              returnKeyType="send"
            />
            <TouchableOpacity
              testID="coach-send"
              accessibilityRole="button"
              accessibilityLabel={t('coach.send')}
              onPress={() => send()}
              disabled={!input.trim() || sending}
              style={{ width: 40, height: 40, borderRadius: 20, backgroundColor: input.trim() ? colors.brandPrimary : colors.surface3, alignItems: 'center', justifyContent: 'center' }}
            >
              <Ionicons name="arrow-up" size={20} color={input.trim() ? colors.onBrand : colors.muted} />
            </TouchableOpacity>
          </View>
        </KeyboardAvoidingView>
      </SafeAreaView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  inputBar: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: spacing.md,
    paddingHorizontal: spacing.lg,
    paddingVertical: spacing.md,
    borderTopWidth: 1,
  },
});

function TypingDots({ color }: { color: string }) {
  const opacity1 = useRef(new Animated.Value(0.3)).current;
  const opacity2 = useRef(new Animated.Value(0.3)).current;
  const opacity3 = useRef(new Animated.Value(0.3)).current;

  useEffect(() => {
    const bounce = (anim: Animated.Value, delay: number) => {
      Animated.loop(
        Animated.sequence([
          Animated.timing(anim, { toValue: 1, duration: 400, delay, useNativeDriver: true }),
          Animated.timing(anim, { toValue: 0.3, duration: 400, useNativeDriver: true }),
        ]),
      ).start();
    };
    bounce(opacity1, 0);
    bounce(opacity2, 200);
    bounce(opacity3, 400);
  }, []);

  return (
    <View style={{ flexDirection: 'row', gap: 4, paddingVertical: 4 }}>
      {[opacity1, opacity2, opacity3].map((o, i) => (
        <Animated.View key={i} style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: color, opacity: o }} />
      ))}
    </View>
  );
}
