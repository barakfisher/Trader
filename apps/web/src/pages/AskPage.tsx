import { useEffect, useRef, useState, type FormEvent } from 'react';
import { observer } from 'mobx-react-lite';
import { Link, useSearch } from '@tanstack/react-router';
import { ExternalLink, MessageCircleQuestion, Plus, Trash2 } from 'lucide-react';

import {
  writtenLanguage,
  type AssistantProposalDraftView,
  type AssistantReplyView,
  type AssistantSourceView,
} from '@traders/shared';

import { AssistantText } from '../components/AssistantText.tsx';
import { Disclaimer } from '../components/Disclaimer.tsx';
import { OwnKeyNotice } from '../components/OwnKeyNotice.tsx';
import { Button, Card, ErrorNote, Spinner } from '../components/ui.tsx';
import { useTranslation } from '../i18n/index.ts';
import { capResetLabel } from '../lib/monthlyCap.ts';
import { formatAge } from '../lib/relativeTime.ts';
import { SERVER_ENGLISH } from '../lib/textDirection.ts';
import { useAssistantConversationsQuery } from '../queries/assistant.ts';
import { useModelAccess } from '../queries/modelAccess.ts';
import { MAX_QUESTION_LENGTH, type AskTurn } from '../stores/AskStore.ts';
import { useStore } from '../stores/context.tsx';
import { leftToRight } from '../i18n/format.ts';

/**
 * The assistant (`/ask` with tools): a conversation, the conversations before
 * it, and a reply that says what it is.
 *
 * An answer is shown with where its facts came from - the sources the server
 * built from the tools that ran - and questions to ask next, which fill the box
 * and are not sent. A decline says why in the page's language; a reply that
 * could not be checked, a spent budget and a missing model are each said
 * plainly, and none of them is an error: only a failure to get any reply is.
 */
export const AskPage = observer(function AskPage() {
  const { ask } = useStore();
  const { t } = useTranslation();
  // A proposal links back to the conversation that drafted it (D393).
  const { conversation } = useSearch({ strict: false }) as { conversation?: string };
  useEffect(() => {
    if (conversation !== undefined && conversation !== ask.conversationId) void ask.open(conversation);
    // Once per link: opening another conversation from the list must not bounce back.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversation]);
  const box = useRef<HTMLTextAreaElement>(null);
  const tooLong = ask.draft.length > MAX_QUESTION_LENGTH;
  // D245, D280: a question that nobody may pay for is not sent; the notice says why.
  const access = useModelAccess();
  const blocked = access.block !== null;
  const fill = (text: string) => {
    ask.setDraft(text);
    box.current?.focus();
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!blocked) void ask.send();
  };

  return (
    <div className="mx-auto max-w-5xl space-y-4 p-4 sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <MessageCircleQuestion className="size-5 text-accent" aria-hidden />
          <h1 className="text-base font-semibold">{t('ask.title')}</h1>
        </div>
        <Button variant="secondary" onClick={ask.startNew} disabled={ask.pending !== null}>
          <span className="inline-flex items-center gap-1">
            <Plus className="size-4" aria-hidden />
            {t('ask.newConversation')}
          </span>
        </Button>
      </header>

      <OwnKeyNotice access={access} />

      {/* minmax(0, ...) on every track: a grid track is otherwise at least as wide as
          its content, so one long conversation title widened the whole page on a phone. */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_16rem]">
        <Card>
          <div className="space-y-4">
            {ask.opening && <Spinner label={t('ask.opening')} />}
            {ask.openError && <ErrorNote message={ask.openError} />}
            {!ask.opening && ask.turns.length === 0 && (
              <div className="space-y-2">
                <p className="text-sm text-text-muted">{t('ask.intro')}</p>
                {/*
                  Questions to start from, one of each kind the assistant answers - three of
                  them the user's own (data/eval/assistant.json, U2 and U6). Filled in, never
                  sent (decision 70). In the page's language: it answers in the language it is
                  asked in (D220).
                */}
                <Suggestions
                  suggestions={[t('ask.examples.portfolio'), t('ask.examples.tour'), t('ask.examples.tools')]}
                  onPick={fill}
                />
              </div>
            )}
            {ask.turns.map((turn, index) => (
              <TurnView key={turn.id} turn={turn} last={index === ask.turns.length - 1} onPick={fill} />
            ))}
          </div>

          <form onSubmit={submit} className="mt-4 space-y-2 border-t border-border-subtle pt-4">
            <label htmlFor="ask-question" className="sr-only">
              {t('ask.label')}
            </label>
            <textarea
              id="ask-question"
              ref={box}
              value={ask.draft}
              onChange={(event) => ask.setDraft(event.target.value)}
              onKeyDown={(event) => {
                // Enter sends, as in a chat box; Shift+Enter is a new line.
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault();
                  if (!blocked) void ask.send();
                }
              }}
              rows={2}
              placeholder={t('ask.placeholder')}
              dir="auto"
              className="w-full resize-y rounded-lg border border-border-subtle bg-surface px-3 py-2 text-sm"
            />
            <div className="flex items-center justify-end gap-3">
              {tooLong && (
                <span className="text-xs text-loss">
                  {t('ask.tooLong', { length: ask.draft.length, max: MAX_QUESTION_LENGTH })}
                </span>
              )}
              <Button
                type="submit"
                disabled={
                  blocked || ask.pending !== null || ask.opening !== null || ask.draft.trim() === '' || tooLong
                }
              >
                {ask.pending ? t('ask.answering') : t('ask.submit')}
              </Button>
            </div>
          </form>
        </Card>

        <History />
      </div>

      <Disclaimer />
    </div>
  );
});

const TurnView = observer(function TurnView({
  turn,
  last,
  onPick,
}: {
  turn: AskTurn;
  last: boolean;
  onPick: (text: string) => void;
}) {
  const { ask } = useStore();
  return (
    <div className="space-y-2">
      <p dir="auto" className="ms-auto w-fit max-w-[85%] rounded-lg bg-surface-hover px-3 py-2 text-sm">
        {turn.question}
      </p>
      {turn.reply === null && turn.error === null && turn.askedAt !== null && <Waiting since={turn.askedAt} />}
      {turn.error !== null && (
        <ErrorNote message={turn.error} onRetry={ask.pending || turn.askedAt === null ? undefined : () => ask.retry(turn.id)} />
      )}
      {turn.reply !== null && (
        <ReplyView reply={turn.reply} repliedAt={turn.repliedAt} showSuggestions={last} onPick={onPick} />
      )}
    </div>
  );
});

/** The seconds since asking, ticking, so a model's minute does not look like a hang. */
function Waiting({ since }: { since: number }) {
  const { t } = useTranslation();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return <Spinner label={t('ask.thinking', { seconds: Math.floor((now - since) / 1000) })} />;
}

const ReplyView = observer(function ReplyView({
  reply,
  repliedAt,
  showSuggestions,
  onPick,
}: {
  reply: AssistantReplyView;
  repliedAt: string | null;
  showSuggestions: boolean;
  onPick: (text: string) => void;
}) {
  const { t } = useTranslation();
  if (reply.outcome === 'cap_reached') {
    // The month it was refused in, so a reply read back later names its own reset.
    return (
      <p role="status" className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-warn">
        {t('ask.outcome.cap_reached', { date: capResetLabel(repliedAt) })}
      </p>
    );
  }
  if (
    reply.outcome === 'failed' ||
    reply.outcome === 'budget_reached' ||
    reply.outcome === 'no_model' ||
    reply.outcome === 'own_key_failed' ||
    reply.outcome === 'own_key_required' ||
    reply.outcome === 'no_credit'
  ) {
    // Said in the page's language: the server's wording is a fallback for
    // other callers, and these six mean exactly one thing each.
    return (
      <p role="status" className="rounded-lg border border-warn/40 bg-warn/10 px-3 py-2 text-sm text-warn">
        {t(`ask.outcome.${reply.outcome}`)}
      </p>
    );
  }
  return (
    <div className="space-y-3">
      {reply.outcome === 'decline' && reply.reason && (
        <p className="text-xs uppercase tracking-wide text-text-muted">{t(`ask.declined.${reply.reason}`)}</p>
      )}
      <AssistantText text={reply.text} />
      {reply.fallbackFrom && (
        <p role="status" className="text-xs text-warn">
          {t('models.answerFallback', { model: leftToRight(reply.fallbackFrom) })}
        </p>
      )}
      <Sources sources={reply.sources} />
      {/* An answer may give a view like an advisor's; the catalogue says it is not advice (D386). */}
      {/* A draft ends with its own line, about the real portfolio; two would contradict each other. */}
      {reply.outcome === 'answer' && !reply.proposalDraft && <p className="text-xs text-text-muted">{t('ask.notAdvice')}</p>}
      {reply.proposalDraft && reply.messageId && <DraftCard draft={reply.proposalDraft} messageId={reply.messageId} />}
      {showSuggestions && reply.suggestions.length > 0 && (
        <Suggestions suggestions={reply.suggestions} onPick={onPick} />
      )}
    </div>
  );
});

/**
 * A proposal the assistant drafted because it was asked to (D393). Nothing is
 * written until Add to proposals; approving it there only acknowledges (D387), and
 * the not-advice line is the catalogue's, never the model's (D385).
 */
const DraftCard = observer(function DraftCard({
  draft,
  messageId,
}: {
  draft: AssistantProposalDraftView;
  messageId: string;
}) {
  const { ask } = useStore();
  const { t } = useTranslation();
  const tapping = ask.draftTapping?.messageId === messageId ? ask.draftTapping.tap : null;
  return (
    <section
      aria-label={t('ask.draft.title')}
      className="space-y-2 rounded-lg border border-border-subtle bg-surface-hover/40 p-3"
    >
      <h2 className="text-sm font-semibold text-text-primary">
        {t(`ask.draft.headline.${draft.action}`, { symbol: leftToRight(draft.symbol) })}
      </h2>
      <p dir="auto" lang={writtenLanguage(draft.reason)} className="text-sm text-text-muted">
        {draft.reason}
      </p>
      <p className="text-xs text-text-muted">{t('ask.draft.acknowledgeOnly')}</p>
      <p className="text-xs text-text-muted">{t('ask.draft.notAdvice')}</p>
      {ask.draftTapFailed === messageId && <ErrorNote message={t('ask.draft.failed')} />}
      {draft.state === 'open' && (
        <div className="flex flex-wrap gap-2">
          <Button disabled={ask.draftTapping !== null} onClick={() => void ask.answerDraft(messageId, 'add')}>
            {tapping === 'add' ? t('ask.draft.adding') : t('ask.draft.add')}
          </Button>
          <Button
            variant="secondary"
            disabled={ask.draftTapping !== null}
            onClick={() => void ask.answerDraft(messageId, 'close')}
          >
            {tapping === 'close' ? t('ask.draft.closing') : t('ask.draft.close')}
          </Button>
        </div>
      )}
      {draft.state === 'added' && (
        <p role="status" className="text-xs text-text-primary">
          {draft.alreadyOpen ? t('ask.draft.alreadyOpen') : t('ask.draft.added')}{' '}
          {draft.proposalId && (
            <Link
              to="/proposals/$proposalId"
              params={{ proposalId: draft.proposalId }}
              className="text-accent hover:underline"
            >
              {t('ask.draft.openProposal')}
            </Link>
          )}
        </p>
      )}
      {draft.state === 'closed' && (
        <p role="status" className="text-xs text-text-muted">
          {t('ask.draft.closed')}
        </p>
      )}
      {draft.state === 'expired' && (
        <p role="status" className="text-xs text-text-muted">
          {t('ask.draft.expired')}
        </p>
      )}
    </section>
  );
});

function Suggestions({ suggestions, onPick }: { suggestions: string[]; onPick: (text: string) => void }) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap gap-1.5 max-sm:gap-2.5" aria-label={t('ask.suggestions')}>
      {suggestions.map((suggestion) => (
        <button
          key={suggestion}
          lang={writtenLanguage(suggestion)}
          dir="auto"
          type="button"
          onClick={() => onPick(suggestion)}
          className="tap-compact rounded-full bg-surface-hover px-2.5 py-1 text-xs text-text-muted hover:text-text-primary max-sm:py-2"
        >
          {suggestion}
        </button>
      ))}
    </div>
  );
}

/** Where the reply's facts came from: built by the server from the tools that ran. */
function Sources({ sources }: { sources: AssistantSourceView[] }) {
  const { t } = useTranslation();
  if (sources.length === 0) return null;
  return (
    <div className="space-y-1">
      <p className="text-2xs uppercase tracking-wide text-text-muted">{t('ask.sources', { count: sources.length })}</p>
      <ul className="space-y-0.5 text-xs text-text-muted">
        {sources.map((source, index) => (
          <li key={`${source.label}-${index}`} {...SERVER_ENGLISH}>
            <SourceLabel source={source} />
          </li>
        ))}
      </ul>
    </div>
  );
}

function SourceLabel({ source }: { source: AssistantSourceView }) {
  if (source.url) {
    return (
      <a href={source.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 hover:underline max-sm:min-h-11">
        {source.label}
        <ExternalLink className="size-3" aria-hidden />
      </a>
    );
  }
  if (source.link) {
    return (
      <Link to={source.link as never} className="hover:underline max-sm:inline-flex max-sm:min-h-11 max-sm:items-center">
        {source.label}
      </Link>
    );
  }
  return <span>{source.label}</span>;
}

/** The conversations before this one, newest first: open one, or delete it. */
const History = observer(function History() {
  const { ask } = useStore();
  const { t } = useTranslation();
  const conversations = useAssistantConversationsQuery();
  const [failed, setFailed] = useState<string | null>(null);
  const remove = async (id: string) => {
    if (!window.confirm(t('ask.deleteConfirm'))) return;
    setFailed(null);
    try {
      await ask.remove(id);
    } catch {
      setFailed(t('ask.deleteFailed'));
    }
  };
  return (
    <Card title={t('ask.history')}>
      {conversations.isPending && <Spinner label={t('ask.historyLoading')} />}
      {conversations.error && <ErrorNote message={t('ask.historyFailed')} onRetry={() => void conversations.refetch()} />}
      {failed && <ErrorNote message={failed} />}
      {conversations.data?.length === 0 && <p className="text-xs text-text-muted">{t('ask.historyEmpty')}</p>}
      <ul className="space-y-1">
        {conversations.data?.map((conversation) => (
          <li key={conversation.id} className="flex items-start gap-1">
            <button
              type="button"
              onClick={() => void ask.open(conversation.id)}
              aria-current={conversation.id === ask.conversationId ? 'true' : undefined}
              disabled={ask.pending !== null}
              className={`min-w-0 flex-1 rounded px-2 py-1 text-start text-xs hover:bg-surface-hover ${
                conversation.id === ask.conversationId ? 'bg-surface-hover text-text-primary' : 'text-text-muted'
              }`}
            >
              <span dir="auto" className="block truncate">
                {conversation.title}
              </span>
              <span className="block text-2xs">{formatAge(conversation.updatedAt)}</span>
            </button>
            <button
              type="button"
              onClick={() => void remove(conversation.id)}
              aria-label={t('ask.delete', { title: conversation.title })}
              className="rounded p-1 text-text-muted hover:text-loss"
            >
              <Trash2 className="size-3.5" aria-hidden />
            </button>
          </li>
        ))}
      </ul>
      <p className="mt-2 text-2xs text-text-muted">{t('ask.retention')}</p>
    </Card>
  );
});
