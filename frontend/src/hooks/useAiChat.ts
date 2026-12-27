import { useCallback, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  askAiStream,
  getInstitutes,
  getSubjectsPage,
  getTeacherCard,
  isAbortError,
  type AiQuery,
  type AiSearchResponse,
  type Institute,
  type Subject,
} from "../api";
import {
  EMPTY_CONTEXT,
  readContextFromParams,
  type MissionContext,
} from "../components/AiMissionFilters";
import {
  AI_HISTORY_KEY,
  AI_HISTORY_LIMIT,
  buildPartialAiResponse,
  newAiTurnId,
  readAiHistory,
  type ChatMessage,
  type StreamingTurn,
} from "../components/AiChatTurn";
import { useToast } from "../components/ToastProvider";
import { toRussianErrorMessage } from "../lib/errorMessages";
import { instituteLabel } from "../lib/labels";

/** Хук состояния диалога ИИ-ассистента, синхронизации URL-контекста и SSE-потока. */
export function useAiChat() {
  const [searchParams, setSearchParams] = useSearchParams();
  const toast = useToast();

  const [institutes, setInstitutes] = useState<Institute[]>([]);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [subjectsTotal, setSubjectsTotal] = useState<number | null>(null);
  const [subjectsLoading, setSubjectsLoading] = useState(false);
  const [subjectSearch, setSubjectSearch] = useState("");
  const [subjectLabel, setSubjectLabel] = useState("");
  const [context, setContext] = useState<MissionContext>(() => readContextFromParams(searchParams));
  const [teacherName, setTeacherName] = useState<string | null>(null);
  const [teacherQuery, setTeacherQuery] = useState("");
  const [teacherLoading, setTeacherLoading] = useState(false);
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [history, setHistory] = useState<ChatMessage[]>(readAiHistory);
  const [activeTurn, setActiveTurn] = useState<StreamingTurn | null>(null);

  const controllerRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef(0);
  const activeTurnRef = useRef<StreamingTurn | null>(null);
  const autoSentKeyRef = useRef<string | null>(null);
  const prevSearchParamsRef = useRef<string | null>(null);
  const teacherNameRef = useRef<string | null>(null);
  teacherNameRef.current = teacherName;

  const syncActiveTurn = useCallback((next: StreamingTurn | null) => {
    activeTurnRef.current = next;
    setActiveTurn(next);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    getInstitutes(controller.signal).then((d) => { if (!controller.signal.aborted) setInstitutes(d); }).catch(() => undefined);
    return () => controller.abort();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setSubjectsLoading(true);
    getSubjectsPage({
      q: subjectSearch || undefined,
      limit: subjectSearch ? 50 : 100,
      institute_id: context.institute_id || undefined,
      include_id: context.subject_id ? Number(context.subject_id) || undefined : undefined,
    }, controller.signal).then(({ items, total }) => {
      if (controller.signal.aborted) return;
      setSubjects(items);
      setSubjectsTotal(total);
      if (context.subject_id) {
        const matched = items.find((item) => String(item.id) === context.subject_id);
        if (matched) setSubjectLabel(matched.canonical_name);
      }
    }).catch(() => undefined).finally(() => { if (!controller.signal.aborted) setSubjectsLoading(false); });
    return () => controller.abort();
  }, [context.institute_id, context.subject_id, subjectSearch]);

  const searchParamsKey = searchParams.toString();

  // Синхронизируем context из URL только при изменении самого URL (без возврата сброшенных фильтров).
  useEffect(() => {
    const prevKey = prevSearchParamsRef.current;
    prevSearchParamsRef.current = searchParamsKey;
    const urlCtx = readContextFromParams(searchParams);

    if (prevKey !== null && prevKey !== searchParamsKey) {
      const prevCtx = readContextFromParams(new URLSearchParams(prevKey));
      setContext((prev) => ({
        institute_id: urlCtx.institute_id !== prevCtx.institute_id ? urlCtx.institute_id : prev.institute_id,
        subject_id: urlCtx.subject_id !== prevCtx.subject_id ? urlCtx.subject_id : prev.subject_id,
        teacher_id: urlCtx.teacher_id !== prevCtx.teacher_id ? urlCtx.teacher_id : prev.teacher_id,
        material_type: urlCtx.material_type !== prevCtx.material_type ? urlCtx.material_type : prev.material_type,
      }));
      if (!urlCtx.teacher_id && prevCtx.teacher_id) {
        setTeacherName(null);
        setTeacherQuery("");
      }
      if (!urlCtx.subject_id && prevCtx.subject_id) setSubjectLabel("");
    }

    if (!urlCtx.teacher_id) return;
    const controller = new AbortController();
    setTeacherLoading(true);
    getTeacherCard(urlCtx.teacher_id, {}, controller.signal).then((card) => {
      if (!controller.signal.aborted) { setTeacherName(card.full_name); setTeacherQuery(card.full_name); }
    }).catch(() => undefined).finally(() => { if (!controller.signal.aborted) setTeacherLoading(false); });
    return () => controller.abort();
  }, [searchParams, searchParamsKey]);

  useEffect(() => {
    try { window.sessionStorage.setItem(AI_HISTORY_KEY, JSON.stringify(history)); } catch { /* ignore */ }
  }, [history]);

  const appendHistory = useCallback((entry: ChatMessage) => {
    setHistory((prev) => [...prev, entry].slice(-AI_HISTORY_LIMIT));
  }, []);

  const stopStreaming = useCallback(() => {
    if (!controllerRef.current) return;
    const snapshot = activeTurnRef.current;
    controllerRef.current.abort();
    controllerRef.current = null;
    requestSeqRef.current += 1;
    setSending(false);
    syncActiveTurn(null);
    if (snapshot && snapshot.text.trim().length > 0) {
      appendHistory({
        id: snapshot.id,
        question: snapshot.question,
        context: snapshot.context,
        teacherName: snapshot.teacherName,
        answer: buildPartialAiResponse(snapshot),
        createdAt: snapshot.createdAt,
        stopped: true,
      });
    }
  }, [appendHistory, syncActiveTurn]);

  const send = useCallback(
    async (rawQuestion: string, ctx: MissionContext): Promise<boolean> => {
      const text = rawQuestion.trim();
      if (!text) {
        toast.info("Введите вопрос — например, «Кто такой светлый джедай?».");
        return false;
      }
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const seq = requestSeqRef.current + 1;
      requestSeqRef.current = seq;

      const turn: StreamingTurn = {
        id: newAiTurnId(),
        question: text,
        context: ctx,
        teacherName: ctx.teacher_id ? teacherNameRef.current : null,
        createdAt: new Date().toISOString(),
        meta: null,
        text: "",
      };
      setSending(true);
      syncActiveTurn(turn);
      setQuestion("");

      let completed = false;
      let streamError: Error | null = null;
      const isCurrent = () => requestSeqRef.current === seq && controllerRef.current === controller;
      const query: AiQuery = {
        q: text,
        institute_id: ctx.institute_id || undefined,
        subject_id: ctx.subject_id || undefined,
        teacher_id: ctx.teacher_id || undefined,
        material_type: ctx.material_type || undefined,
      };
      const recordFailedTurn = (err: unknown) => {
        const prev = activeTurnRef.current ?? turn;
        const localized = toRussianErrorMessage(err, "ai");
        if (prev.text.trim().length === 0) setQuestion((qPrev) => (qPrev.trim() ? qPrev : prev.question));
        appendHistory({
          id: prev.id, question: prev.question, context: prev.context, teacherName: prev.teacherName,
          answer: buildPartialAiResponse(prev), createdAt: prev.createdAt, incompleteError: localized,
        });
        syncActiveTurn(null);
        toast.error(localized);
      };

      try {
        await askAiStream(
          query,
          {
            onMeta: (meta) => {
              if (!isCurrent()) return;
              const prev = activeTurnRef.current;
              if (prev?.id === turn.id) syncActiveTurn({ ...prev, meta });
            },
            onDelta: ({ text: chunk }) => {
              if (!isCurrent()) return;
              const prev = activeTurnRef.current;
              if (prev?.id === turn.id) syncActiveTurn({ ...prev, text: prev.text + chunk });
            },
            onDone: (done) => {
              if (!isCurrent()) return;
              const prev = activeTurnRef.current ?? turn;
              completed = true;
              syncActiveTurn(null);
              appendHistory({
                id: prev.id, question: prev.question, context: prev.context, teacherName: prev.teacherName,
                answer: {
                  ...buildPartialAiResponse(prev), answer: done.answer, llm_provider: done.llm_provider,
                  citations_valid: done.citations_valid, citations_stripped: done.citations_stripped,
                },
                createdAt: prev.createdAt,
              });
            },
            onError: (err) => { if (isCurrent()) { streamError = err; recordFailedTurn(err); } },
          },
          controller.signal,
        );
        return completed && !streamError;
      } catch (requestError) {
        if (isAbortError(requestError)) return false;
        if (isCurrent()) recordFailedTurn(requestError);
        return false;
      } finally {
        if (isCurrent()) {
          controllerRef.current = null;
          setSending(false);
          if (activeTurnRef.current?.id === turn.id && !streamError && !completed) syncActiveTurn(null);
        }
      }
    },
    [appendHistory, syncActiveTurn, toast],
  );

  useEffect(() => {
    const initialQuestion = searchParams.get("q");
    if (!initialQuestion) { autoSentKeyRef.current = null; return; }
    if (autoSentKeyRef.current === searchParamsKey) return;
    autoSentKeyRef.current = searchParamsKey;
    const urlContext = readContextFromParams(searchParams);
    setContext(urlContext);
    let cancelled = false;
    void send(initialQuestion, urlContext).then((completed) => {
      if (cancelled && !completed) { autoSentKeyRef.current = null; return; }
      setSearchParams((prev) => {
        if (!prev.has("q")) return prev;
        const next = new URLSearchParams(prev);
        next.delete("q");
        return next;
      }, { replace: true });
    });
    return () => { cancelled = true; if (controllerRef.current) autoSentKeyRef.current = null; };
  }, [searchParams, searchParamsKey, send, setSearchParams]);

  useEffect(() => () => { controllerRef.current?.abort(); controllerRef.current = null; }, []);

  const clearHistory = useCallback(() => {
    setHistory([]);
    try { window.sessionStorage.removeItem(AI_HISTORY_KEY); } catch { /* ignore */ }
  }, []);

  const clearTeacherInput = useCallback(() => { setTeacherName(null); setTeacherQuery(""); }, []);

  const resetContext = useCallback((key: keyof MissionContext) => {
    setContext((prev) => ({ ...prev, [key]: "" }));
    if (key === "teacher_id") clearTeacherInput();
    if (key === "subject_id") setSubjectLabel("");
    const next = new URLSearchParams(searchParams);
    next.delete(key);
    next.delete("q");
    setSearchParams(next, { replace: true });
  }, [clearTeacherInput, searchParams, setSearchParams]);

  const resetAllContext = useCallback(() => {
    setContext(EMPTY_CONTEXT);
    clearTeacherInput();
    setSubjectLabel("");
    setSearchParams(new URLSearchParams(), { replace: true });
  }, [clearTeacherInput, setSearchParams]);

  const resolveContextLabels = useCallback(
    (applied: AiSearchResponse["applied_context"], msgTeacher: string | null) => ({
      institute: (() => {
        const inst = institutes.find((i) => String(i.id) === String(applied?.institute_id ?? ""));
        return inst ? instituteLabel(inst) : undefined;
      })(),
      subject: subjects.find((s) => String(s.id) === String(applied?.subject_id ?? ""))?.canonical_name ?? (subjectLabel || undefined),
      teacher: msgTeacher ?? undefined,
    }),
    [institutes, subjectLabel, subjects],
  );

  return {
    institutes, subjects, subjectsTotal, subjectsLoading, subjectLabel, setSubjectSearch, setSubjectLabel,
    context, setContext, teacherName, setTeacherName, teacherQuery, setTeacherQuery, teacherLoading,
    question, setQuestion, sending, history, activeTurn, send, stopStreaming, clearHistory,
    clearTeacherInput, resetContext, resetAllContext, resolveContextLabels,
  };
}
