import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import type {
  AuthenticatedUser,
  FlashcardStatus,
  InstitutionDiscovery,
  LearningPromptMode,
  LearningToolKind,
  PersonalLearningAttachment,
  PersonalLearningAttachmentStatus,
  PersonalLearningSessionSummary,
  PersonalLearningStudyResource,
  PersonalLearningTurn,
  PracticeExamActiveAttempt,
  PracticeExamAttemptRecord,
  PracticeQuizAttemptRecord,
  QuizDifficulty,
} from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import type { AppRouteId } from "../../auth/routeGuard";
import { RichAcademicContent } from "../../components/common/RichAcademicContent";
import {
  exportAcademicPdf,
  renderMarkdownMathToHtml,
} from "../../utils/pdfExport";
import { StatusBadge, ThemePreferenceControl, ThemeToggleButton } from "../../components/common/UiPrimitives";
import { FlashcardDeckViewer } from "../../components/learning/FlashcardDeckViewer";
import { groupUniqueSources } from "../../components/learning/flashcardHelpers";
import {
  AwardIcon,
  BookOpenIcon,
  ChatBubbleIcon,
  ChevronsRightIcon,
  DotsHorizontalIcon,
  EditIcon,
  FileTextIcon,
  FlipIcon,
  HelpCircleIcon,
  HomeIcon,
  InstitutionIcon,
  LayersIcon,
  LibraryIcon,
  PlusIcon,
  SearchIcon,
  SendArrowIcon,
  SidebarToggleIcon,
  StudioSparkIcon,
  TrashIcon,
} from "../../components/learning/LearningIcons";
import { MindMapViewer } from "../../components/learning/MindMapViewer";
import { PracticeExamViewer } from "../../components/learning/PracticeExamViewer";
import { PracticeQuizViewer } from "../../components/learning/PracticeQuizViewer";
import { useTenant } from "../../tenant/TenantContext";
import { useActionFeedback } from "../common/useActionFeedback";
import {
  clearLearningSession,
  consumeClassroomMaterialHandoff,
  formatSourcePageLabel,
  loadLearningSession,
  mapSessionAttachments,
  mapSessionDetailToChatEntries,
  NEW_CHAT_SENTINEL,
  readActiveSessionHint,
  resolveInitialSessionIdToOpen,
  saveLearningSession,
  toActiveAttachmentIds,
  toActiveAttachmentRefs,
  writeActiveSessionHint,
  type LearningAttachmentEntry,
  type LearningChatEntry,
} from "./learningSessionState";

const MAX_ATTACHMENTS = 5;

export interface StudentLearningPageProps {
  user?: AuthenticatedUser | null;
  institutions?: InstitutionDiscovery[];
  selectedInstitution?: InstitutionDiscovery | null;
  onNavigate?: (route: AppRouteId) => void;
  onSelectInstitution?: (tenantId: string) => void;
  onLogout?: () => void;
  authBusy?: boolean;
}

function attachmentTone(
  status: PersonalLearningAttachmentStatus,
): "success" | "warning" | "danger" {
  if (status === "ready") return "success";
  if (status === "partial") return "warning";
  return "danger";
}

function attachmentStatusLabel(status: PersonalLearningAttachmentStatus): string {
  if (status === "ready") return "Ready";
  if (status === "partial") return "Partial";
  return "Could Not Read";
}

function attachmentKindLabel(att: PersonalLearningAttachment): string {
  if (att.kind === "pdf") return "PDF";
  if (att.kind === "image") return "Image (OCR)";
  return "Text";
}

function formatResourceScope(
  scope: PersonalLearningStudyResource["source_scope"],
): string {
  if (scope === "materials") return "From Materials";
  if (scope === "conversation") return "From Conversation";
  if (scope === "combined") return "Topic + Materials";
  return "Selected Topic";
}

function formatShortDate(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return "";
  return parsed.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  });
}

function resourceKindLabel(kind: LearningToolKind): string {
  if (kind === "study_notes") return "Notes";
  if (kind === "academic_insights") return "Insights";
  if (kind === "mind_map") return "Mind Map";
  if (kind === "flashcards") return "Flashcards";
  if (kind === "practice_exam") return "Practice Exam";
  return "Practice Quiz";
}

function extractNoteHeadings(markdown: string): Array<{ id: string; text: string }> {
  const headings: Array<{ id: string; text: string }> = [];
  for (const line of markdown.split(/\r?\n/)) {
    const match = line.match(/^#{1,2}\s+(.+)$/);
    if (match) {
      const clean = match[1].replace(/[*`]/g, "").trim();
      if (clean) {
        headings.push({ id: `sec-${headings.length}`, text: clean });
      }
    }
  }
  return headings;
}

function resourceMetaSubtitle(res: PersonalLearningStudyResource): string {
  const date = formatShortDate(res.updated_at) || "Today";
  if (res.tool_kind === "flashcards" && res.flashcards) {
    return `${res.flashcards.cards.length} cards · ${date}`;
  }
  if (res.tool_kind === "mind_map" && res.mind_map) {
    return `${res.mind_map.nodes.length} concepts · ${date}`;
  }
  if (res.tool_kind === "practice_quiz" && res.practice_quiz) {
    return `${res.practice_quiz.questions.length} Qs · ${date}`;
  }
  if (res.tool_kind === "practice_exam" && res.practice_exam) {
    return `${res.practice_exam.question_count} Qs · ${res.practice_exam.duration_minutes}m · ${date}`;
  }
  return `${resourceKindLabel(res.tool_kind)} · ${date}`;
}

export function StudentLearningPage({
  user,
  institutions = [],
  selectedInstitution = null,
  onNavigate,
  onSelectInstitution,
  onLogout,
  authBusy = false,
}: StudentLearningPageProps = {}) {
  const { apiClient, snapshot: auth } = useAuth();
  const { snapshot: tenant, controller: tenantController } = useTenant();
  const effectiveUser = user ?? auth.user;
  const effectiveInst = selectedInstitution ?? tenant.selectedInstitution;
  const userId = effectiveUser?.user_id;
  const tenantId = tenant.selectedTenantId;
  const feedback = useActionFeedback();

  const initial = loadLearningSession(tenantController, userId, tenantId);
  const [sessionId, setSessionId] = useState<string | null>(
    () => initial?.sessionId ?? null,
  );
  const [sessionTitle, setSessionTitle] = useState<string>(
    () => initial?.sessionTitle ?? "New Study Session",
  );
  const [mode, setMode] = useState<LearningPromptMode>(
    () => initial?.mode ?? "question",
  );
  const [prompt, setPrompt] = useState(() => initial?.prompt ?? "");
  const [messages, setMessages] = useState<LearningChatEntry[]>(
    () => initial?.messages ?? [],
  );
  const [attachments, setAttachments] = useState<LearningAttachmentEntry[]>(
    () => initial?.attachments ?? [],
  );
  const [resources, setResources] = useState<PersonalLearningStudyResource[]>(
    () => initial?.resources ?? [],
  );

  const [sessions, setSessions] = useState<PersonalLearningSessionSummary[]>([]);
  const [library, setLibrary] = useState<PersonalLearningAttachment[]>([]);
  const [activeSection, setActiveSection] = useState<"home" | "library">("home");
  const [navCollapsed, setNavCollapsed] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [studioOpen, setStudioOpen] = useState(true);
  const [materialsTrayOpen, setMaterialsTrayOpen] = useState(false);
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [focusedResourceId, setFocusedResourceId] = useState<string | null>(null);
  const [loadingHistory, setLoadingHistory] = useState(false);

  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");

  const [busy, setBusy] = useState(false);
  const [generatingTool, setGeneratingTool] = useState<LearningToolKind | null>(
    null,
  );
  const [toolTopic, setToolTopic] = useState("");
  const [quizDifficulty, setQuizDifficulty] = useState<QuizDifficulty>("medium");
  const [examQuestionCount, setExamQuestionCount] = useState<number>(6);
  const [examDurationMinutes, setExamDurationMinutes] = useState<number>(15);
  const [copiedResourceId, setCopiedResourceId] = useState<string | null>(null);
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null);
  const [uploadingLabel, setUploadingLabel] = useState<string | null>(null);
  const [showNoteDrawer, setShowNoteDrawer] = useState(false);
  const [noteTitle, setNoteTitle] = useState("");
  const [noteContent, setNoteContent] = useState("");
  const [libraryQuery, setLibraryQuery] = useState("");
  const [libraryFilter, setLibraryFilter] = useState<"all" | "pdf" | "image" | "text">("all");
  const [resourceMenuOpen, setResourceMenuOpen] = useState(false);
  const [studioSettingsOpen, setStudioSettingsOpen] = useState(false);
  const [isNearBottom, setIsNearBottom] = useState(true);

  const nextIdRef = useRef((initial?.messages.length ?? 0) + 1);
  const threadEndRef = useRef<HTMLDivElement | null>(null);
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const loadedScopeRef = useRef<string | null>(
    userId && tenantId ? `${userId}:${tenantId}` : null,
  );

  const openSession = useCallback(
    async (targetSessionId: string) => {
      if (!tenantId || !userId) return;
      const res = await apiClient.GET(
        "/api/v1/tenants/{tenant_id}/learning/sessions/{session_id}",
        {
          params: {
            path: { tenant_id: tenantId, session_id: targetSessionId },
          },
        },
      );
      if (res.data) {
        const loadedResources = res.data.resources ?? [];
        setSessionId(res.data.session_id);
        setSessionTitle(res.data.title);
        setMode(res.data.mode);
        setMessages(mapSessionDetailToChatEntries(res.data));
        setAttachments(mapSessionAttachments(res.data.attachments));
        setResources(loadedResources);
        setActiveSection("home");
        setMobileNavOpen(false);
        setMaterialsTrayOpen(false);
        setPrompt("");
        setRenamingId(null);
        const activeExam = loadedResources.find(
          (r) =>
            r.tool_kind === "practice_exam" &&
            r.practice_exam?.active_attempt != null,
        );
        setFocusedResourceId(activeExam ? activeExam.resource_id : null);
        writeActiveSessionHint(userId, tenantId, res.data.session_id);
      }
    },
    [apiClient, tenantId, userId],
  );

  const refreshSidebarLists = useCallback(
    async (hydrateIfExplicitHint: boolean) => {
      if (!tenantId || !userId) return;
      setLoadingHistory(true);
      try {
        const [sessRes, libRes] = await Promise.all([
          apiClient.GET("/api/v1/tenants/{tenant_id}/learning/sessions", {
            params: { path: { tenant_id: tenantId }, query: { limit: 40 } },
          }),
          apiClient.GET("/api/v1/tenants/{tenant_id}/learning/materials", {
            params: { path: { tenant_id: tenantId }, query: { limit: 50 } },
          }),
        ]);
        const nextSessions = sessRes.data?.items ?? [];
        const nextLibrary = libRes.data?.items ?? [];
        setSessions(nextSessions);
        setLibrary(nextLibrary);

        // Fresh logins have hint === null and must NEVER open the latest chat automatically.
        // Only restore when an explicit session was opened in this browser tab session.
        if (hydrateIfExplicitHint && nextSessions.length > 0) {
          const explicitId = resolveInitialSessionIdToOpen(
            readActiveSessionHint(userId, tenantId),
            nextSessions,
          );
          if (explicitId) {
            await openSession(explicitId);
          }
        }
      } finally {
        setLoadingHistory(false);
      }
    },
    [apiClient, openSession, tenantId, userId],
  );

  // Initial load + scope change reload.
  useEffect(() => {
    if (!tenantId || !userId) return;
    const scopeKey = `${userId}:${tenantId}`;
    const scopeChanged = scopeKey !== loadedScopeRef.current;
    loadedScopeRef.current = scopeKey;

    const cached = loadLearningSession(tenantController, userId, tenantId);
    if (scopeChanged) {
      setSessionId(cached?.sessionId ?? null);
      setSessionTitle(cached?.sessionTitle ?? "New Study Session");
      setMode(cached?.mode ?? "question");
      setPrompt(cached?.prompt ?? "");
      setMessages(cached?.messages ?? []);
      setAttachments(cached?.attachments ?? []);
      setResources(cached?.resources ?? []);
      setFocusedResourceId(null);
      nextIdRef.current = (cached?.messages.length ?? 0) + 1;
    }

    const coldWorkspace =
      !cached ||
      (cached.sessionId === null &&
        cached.messages.length === 0 &&
        cached.resources.length === 0);

    const handoff = consumeClassroomMaterialHandoff(userId, tenantId);
    if (handoff) {
      setSessionId(null);
      setSessionTitle(handoff.classroomTitle ?? handoff.attachment.title);
      setMode("question");
      setMessages([]);
      setAttachments([{ attachment: handoff.attachment, included: true }]);
      setResources([]);
      setFocusedResourceId(null);
      setActiveSection("home");
      setPrompt(`Explain the key concepts from "${handoff.attachment.title}".`);
      void refreshSidebarLists(false);
    } else {
      void refreshSidebarLists(coldWorkspace);
    }
  }, [refreshSidebarLists, tenantController, tenantId, userId]);

  // Keep instant route-switch cache updated scoped cleanly to (userId, tenantId).
  useEffect(() => {
    if (!userId || !tenantId) return;
    saveLearningSession(tenantController, {
      userId,
      tenantId,
      sessionId,
      sessionTitle,
      mode,
      prompt,
      messages,
      attachments,
      resources,
    });
  }, [
    attachments,
    messages,
    mode,
    prompt,
    resources,
    sessionId,
    sessionTitle,
    tenantController,
    tenantId,
    userId,
  ]);

  useEffect(() => {
    setResourceMenuOpen(false);
  }, [focusedResourceId]);

  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 210)}px`;
  }, [prompt, activeSection, sessionId]);

  useEffect(() => {
    if (!isNearBottom) return;
    threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [messages.length, busy, isNearBottom]);

  if (!tenantId || !userId) return null;

  const syncSessionAttachments = async (nextList: LearningAttachmentEntry[]) => {
    if (!sessionId) return;
    const nextIds = toActiveAttachmentIds(nextList);
    await apiClient.PATCH(
      "/api/v1/tenants/{tenant_id}/learning/sessions/{session_id}",
      {
        params: { path: { tenant_id: tenantId, session_id: sessionId } },
        body: { attachment_ids: nextIds },
      },
    );
    void refreshSidebarLists(false);
  };

  const buildHistory = (entries: LearningChatEntry[]): PersonalLearningTurn[] =>
    entries.slice(-10).map((entry) => ({
      role: entry.role,
      content: entry.content,
    }));

  const activeAttachmentRefs = toActiveAttachmentRefs(attachments);
  const activeAttachmentIds = toActiveAttachmentIds(attachments);
  const activeTitles = attachments
    .filter((item) => item.included && item.attachment.status !== "unreadable")
    .slice(0, MAX_ATTACHMENTS)
    .map((item) => item.attachment.title);

  const submitPrompt = async (
    rawPrompt: string,
    selectedMode: LearningPromptMode,
  ) => {
    const trimmed = rawPrompt.trim();
    if (!trimmed || busy || uploadingLabel) return;

    const historyPayload = buildHistory(messages);
    const userEntry: LearningChatEntry = {
      id: `msg-${nextIdRef.current++}`,
      role: "user",
      content: trimmed,
      mode: selectedMode,
      attachedTitles: activeTitles.length > 0 ? activeTitles : undefined,
    };

    setActiveSection("home");
    setFocusedResourceId(null);
    setMessages((prev) => [...prev, userEntry]);
    setPrompt("");

    const ok = await feedback.runApiAction({
      setBusy,
      call: () =>
        apiClient.POST("/api/v1/tenants/{tenant_id}/learning/ask", {
          params: { path: { tenant_id: tenantId } },
          body: {
            prompt: trimmed,
            mode: selectedMode,
            session_id: sessionId,
            history: historyPayload,
            attachments: activeAttachmentRefs,
            attachment_ids: activeAttachmentIds,
          },
        }),
      fallbackError:
        "Could not generate an explanation right now. Please try again.",
      onSuccess: (data) => {
        if (data.session_id) {
          setSessionId(data.session_id);
          writeActiveSessionHint(userId, tenantId, data.session_id);
        }
        if (data.session_title) {
          setSessionTitle(data.session_title);
        }
        setMessages((prev) => [
          ...prev,
          {
            id: `msg-${nextIdRef.current++}`,
            role: "assistant",
            content: data.answer,
            mode: data.mode,
            followUps: data.follow_up_prompts,
            sources: data.sources,
            truncated: data.truncated,
          },
        ]);
        void refreshSidebarLists(false);
      },
    });

    if (!ok) {
      setMessages((prev) => prev.filter((item) => item.id !== userEntry.id));
      setPrompt(trimmed);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void submitPrompt(prompt, mode);
  };

  const handleComposerKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void submitPrompt(prompt, mode);
    }
  };

  const handleNewChat = () => {
    setSessionId(null);
    setSessionTitle("New Study Session");
    setMode("question");
    setPrompt("");
    setMessages([]);
    setAttachments([]);
    setResources([]);
    setFocusedResourceId(null);
    setActiveSection("home");
    setMaterialsTrayOpen(false);
    setMobileNavOpen(false);
    setRenamingId(null);
    feedback.setActionError(null);
    clearLearningSession(tenantController, userId, tenantId);
    writeActiveSessionHint(userId, tenantId, NEW_CHAT_SENTINEL);
  };

  const handleRenameSession = async (targetSessionId: string) => {
    const clean = renameDraft.trim();
    if (!clean) {
      setRenamingId(null);
      return;
    }
    await feedback.runApiAction({
      call: () =>
        apiClient.PATCH(
          "/api/v1/tenants/{tenant_id}/learning/sessions/{session_id}",
          {
            params: { path: { tenant_id: tenantId, session_id: targetSessionId } },
            body: { title: clean },
          },
        ),
      fallbackError: "Could not rename session.",
      onSuccess: (updated) => {
        if (sessionId === targetSessionId) {
          setSessionTitle(updated.title);
        }
        setRenamingId(null);
        void refreshSidebarLists(false);
      },
    });
  };

  const handleDeleteSession = async (targetSessionId: string) => {
    await feedback.runApiAction({
      call: () =>
        apiClient.DELETE(
          "/api/v1/tenants/{tenant_id}/learning/sessions/{session_id}",
          {
            params: { path: { tenant_id: tenantId, session_id: targetSessionId } },
          },
        ),
      fallbackError: "Could not delete session.",
      onSuccess: () => {
        if (sessionId === targetSessionId) {
          handleNewChat();
        }
        void refreshSidebarLists(false);
      },
    });
  };

  const handleUseLibraryItem = (item: PersonalLearningAttachment) => {
    if (item.status === "unreadable") return;
    setActiveSection("home");
    setMobileNavOpen(false);
    setAttachments((prev) => {
      const exists = prev.some(
        (entry) => entry.attachment.attachment_id === item.attachment_id,
      );
      if (exists) {
        const next = prev.map((entry) =>
          entry.attachment.attachment_id === item.attachment_id
            ? { ...entry, included: true }
            : entry,
        );
        void syncSessionAttachments(next);
        return next;
      }
      if (prev.length >= MAX_ATTACHMENTS) {
        feedback.setActionError(null);
        return prev;
      }
      const next = [...prev, { attachment: item, included: true }];
      void syncSessionAttachments(next);
      return next;
    });
  };

  const handleDeleteLibraryItem = async (attachmentId: string) => {
    await feedback.runApiAction({
      call: () =>
        apiClient.DELETE(
          "/api/v1/tenants/{tenant_id}/learning/materials/{attachment_id}",
          {
            params: { path: { tenant_id: tenantId, attachment_id: attachmentId } },
          },
        ),
      fallbackError: "Could not remove material from library.",
      onSuccess: () => {
        setAttachments((prev) =>
          prev.filter((item) => item.attachment.attachment_id !== attachmentId),
        );
        void refreshSidebarLists(false);
      },
    });
  };

  const handleFileSelected = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;

    if (attachments.length >= MAX_ATTACHMENTS) {
      return;
    }

    setUploadingLabel(
      file.type.startsWith("image/")
        ? `Reading text from ${file.name}...`
        : `Extracting text from ${file.name}...`,
    );

    const formData = new FormData();
    formData.append("file", file);

    await feedback.runApiAction({
      call: () =>
        apiClient.POST("/api/v1/tenants/{tenant_id}/learning/attachments/file", {
          params: { path: { tenant_id: tenantId } },
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          body: formData as any,
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          bodySerializer: (body: any) => body,
        }),
      fallbackError:
        "Could not process this file. Please upload a valid PDF, image, or text file.",
      onSuccess: (created) => {
        setAttachments((prev) => {
          const next = [
            ...prev.filter(
              (item) => item.attachment.attachment_id !== created.attachment_id,
            ),
            { attachment: created, included: created.status !== "unreadable" },
          ];
          void syncSessionAttachments(next);
          return next;
        });
        void refreshSidebarLists(false);
      },
    });

    setUploadingLabel(null);
  };

  const handleAddTextNote = async (e: FormEvent) => {
    e.preventDefault();
    const clean = noteContent.trim();
    if (!clean || attachments.length >= MAX_ATTACHMENTS) return;

    setUploadingLabel("Processing study text...");
    await feedback.runApiAction({
      call: () =>
        apiClient.POST("/api/v1/tenants/{tenant_id}/learning/attachments/text", {
          params: { path: { tenant_id: tenantId } },
          body: {
            title: noteTitle.trim() || null,
            content: clean,
          },
        }),
      fallbackError: "Could not process study text.",
      onSuccess: (created) => {
        setAttachments((prev) => {
          const next = [
            ...prev.filter(
              (item) => item.attachment.attachment_id !== created.attachment_id,
            ),
            { attachment: created, included: true },
          ];
          void syncSessionAttachments(next);
          return next;
        });
        setNoteTitle("");
        setNoteContent("");
        setShowNoteDrawer(false);
        void refreshSidebarLists(false);
      },
    });
    setUploadingLabel(null);
  };

  const toggleAttachment = (attachmentId: string) => {
    setAttachments((prev) => {
      const next = prev.map((item) =>
        item.attachment.attachment_id === attachmentId
          ? { ...item, included: !item.included }
          : item,
      );
      void syncSessionAttachments(next);
      return next;
    });
  };

  const removeAttachment = (attachmentId: string) => {
    setAttachments((prev) => {
      const next = prev.filter(
        (item) => item.attachment.attachment_id !== attachmentId,
      );
      void syncSessionAttachments(next);
      return next;
    });
  };

  const handleGenerateResource = async (
    toolKind: LearningToolKind,
    options?: { replaceResourceId?: string; overrideTopic?: string | null },
  ) => {
    if (busy || generatingTool || uploadingLabel) return;
    const focusTopic = (
      options?.overrideTopic !== undefined
        ? (options.overrideTopic ?? "")
        : toolTopic.trim() || prompt.trim()
    ).trim();

    if (
      !focusTopic &&
      messages.length === 0 &&
      activeAttachmentRefs.length === 0
    ) {
      return;
    }

    setGeneratingTool(toolKind);
    await feedback.runApiAction({
      call: () =>
        apiClient.POST("/api/v1/tenants/{tenant_id}/learning/resources/generate", {
          params: { path: { tenant_id: tenantId } },
          body: {
            tool_kind: toolKind,
            session_id: sessionId,
            topic: focusTopic || null,
            difficulty: quizDifficulty,
            exam_question_count: examQuestionCount,
            exam_duration_minutes: examDurationMinutes,
            include_conversation: messages.length > 0,
            history: buildHistory(messages),
            attachments: activeAttachmentRefs,
            attachment_ids: activeAttachmentIds,
            replace_resource_id: options?.replaceResourceId ?? null,
          },
        }),
      fallbackError:
        toolKind === "study_notes"
          ? "Could not generate Study Notes right now."
          : toolKind === "academic_insights"
            ? "Could not generate Academic Insights right now."
            : toolKind === "mind_map"
              ? "Could not generate a complete Mind Map right now. Try narrowing the focus topic."
              : toolKind === "flashcards"
                ? "Could not generate Flashcards right now. Try narrowing the focus topic."
                : toolKind === "practice_exam"
                  ? "Could not generate the complete Practice Exam right now. Try fewer questions or a narrower topic."
                  : "Could not generate Practice Quiz right now. Try narrowing the focus topic.",
      onSuccess: (created) => {
        setSessionId(created.session_id);
        if (created.session_title) {
          setSessionTitle(created.session_title);
        }
        writeActiveSessionHint(userId, tenantId, created.session_id);
        setResources((prev) => {
          const filtered = prev.filter(
            (r) => r.resource_id !== created.resource_id,
          );
          return [created, ...filtered];
        });
        setFocusedResourceId(created.resource_id);
        setActiveSection("home");
        void refreshSidebarLists(false);
      },
    });
    setGeneratingTool(null);
  };

  const handleUpdateFlashcards = async (
    resourceId: string,
    statuses: Record<string, FlashcardStatus>,
  ) => {
    await feedback.runApiAction({
      call: () =>
        apiClient.PATCH(
          "/api/v1/tenants/{tenant_id}/learning/resources/{resource_id}/flashcards",
          {
            params: { path: { tenant_id: tenantId, resource_id: resourceId } },
            body: { statuses },
          },
        ),
      fallbackError: "Could not save flashcard progress.",
      onSuccess: (updated) => {
        setResources((prev) =>
          prev.map((r) => (r.resource_id === resourceId ? updated : r)),
        );
      },
    });
  };

  const handleSubmitQuiz = async (
    resourceId: string,
    answers: Record<string, number>,
  ): Promise<PracticeQuizAttemptRecord | null> => {
    let attemptOut: PracticeQuizAttemptRecord | null = null;
    await feedback.runApiAction({
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/learning/resources/{resource_id}/quiz/submit",
          {
            params: { path: { tenant_id: tenantId, resource_id: resourceId } },
            body: { answers },
          },
        ),
      fallbackError: "Could not score quiz attempt.",
      onSuccess: (attempt) => {
        attemptOut = attempt;
        setResources((prev) =>
          prev.map((r) => {
            if (r.resource_id !== resourceId || !r.practice_quiz) return r;
            return {
              ...r,
              practice_quiz: {
                ...r.practice_quiz,
                attempts: [attempt, ...r.practice_quiz.attempts],
              },
            };
          }),
        );
      },
    });
    return attemptOut;
  };

  const handleStartExam = async (
    resourceId: string,
  ): Promise<PracticeExamActiveAttempt | null> => {
    let activeOut: PracticeExamActiveAttempt | null = null;
    await feedback.runApiAction({
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/learning/resources/{resource_id}/exam/start",
          {
            params: { path: { tenant_id: tenantId, resource_id: resourceId } },
          },
        ),
      fallbackError: "Could not start timed practice exam.",
      onSuccess: (active) => {
        activeOut = active;
        setResources((prev) =>
          prev.map((r) => {
            if (r.resource_id !== resourceId || !r.practice_exam) return r;
            return {
              ...r,
              practice_exam: {
                ...r.practice_exam,
                active_attempt: active,
              },
            };
          }),
        );
      },
    });
    return activeOut;
  };

  const handleSaveExamProgress = async (
    resourceId: string,
    attemptId: string,
    answers: Record<string, number>,
    markedForReview: string[],
  ): Promise<PracticeExamActiveAttempt | null> => {
    let activeOut: PracticeExamActiveAttempt | null = null;
    await feedback.runApiAction({
      call: () =>
        apiClient.PATCH(
          "/api/v1/tenants/{tenant_id}/learning/resources/{resource_id}/exam/progress",
          {
            params: { path: { tenant_id: tenantId, resource_id: resourceId } },
            body: {
              attempt_id: attemptId,
              answers,
              marked_for_review: markedForReview,
            },
          },
        ),
      fallbackError: "Could not autosave exam progress.",
      onSuccess: (active) => {
        activeOut = active;
      },
    });
    return activeOut;
  };

  const handleSubmitExam = async (
    resourceId: string,
    attemptId: string,
    answers: Record<string, number>,
    autoSubmitted: boolean,
  ): Promise<PracticeExamAttemptRecord | null> => {
    let attemptOut: PracticeExamAttemptRecord | null = null;
    await feedback.runApiAction({
      call: () =>
        apiClient.POST(
          "/api/v1/tenants/{tenant_id}/learning/resources/{resource_id}/exam/submit",
          {
            params: { path: { tenant_id: tenantId, resource_id: resourceId } },
            body: {
              attempt_id: attemptId,
              answers,
              auto_submitted: autoSubmitted,
            },
          },
        ),
      fallbackError: "Could not score practice exam.",
      onSuccess: (attempt) => {
        attemptOut = attempt;
        setResources((prev) =>
          prev.map((r) => {
            if (r.resource_id !== resourceId || !r.practice_exam) return r;
            return {
              ...r,
              practice_exam: {
                ...r.practice_exam,
                active_attempt: null,
                attempts: [attempt, ...r.practice_exam.attempts],
              },
            };
          }),
        );
      },
    });
    return attemptOut;
  };

  const handleCopyResource = async (resource: PersonalLearningStudyResource) => {
    try {
      await navigator.clipboard.writeText(`${resource.title}\n\n${resource.content}`);
      setCopiedResourceId(resource.resource_id);
      window.setTimeout(() => setCopiedResourceId(null), 1500);
    } catch {
      // Clipboard may be restricted outside secure contexts.
    }
  };

  const handleCopyMessage = async (msg: LearningChatEntry) => {
    try {
      await navigator.clipboard.writeText(msg.content);
      setCopiedMsgId(msg.id);
      window.setTimeout(() => setCopiedMsgId(null), 1500);
    } catch {
      // Ignore clipboard restriction.
    }
  };

  const handleDeleteResource = async (resourceId: string) => {
    await feedback.runApiAction({
      call: () =>
        apiClient.DELETE(
          "/api/v1/tenants/{tenant_id}/learning/resources/{resource_id}",
          {
            params: { path: { tenant_id: tenantId, resource_id: resourceId } },
          },
        ),
      fallbackError: "Could not delete study resource.",
      onSuccess: () => {
        setResources((prev) =>
          prev.filter((r) => r.resource_id !== resourceId),
        );
        if (focusedResourceId === resourceId) {
          setFocusedResourceId(null);
        }
      },
    });
  };

  const canGenerateResource =
    Boolean(toolTopic.trim()) ||
    Boolean(prompt.trim()) ||
    messages.length > 0 ||
    activeAttachmentRefs.length > 0;

  const isHomepage =
    activeSection === "home" &&
    sessionId === null &&
    messages.length === 0 &&
    resources.length === 0 &&
    !focusedResourceId;

  const focusedResource =
    focusedResourceId !== null
      ? resources.find((r) => r.resource_id === focusedResourceId) ?? null
      : null;

  const isActiveTimedExam = Boolean(
    focusedResource?.tool_kind === "practice_exam" &&
    focusedResource.practice_exam?.active_attempt != null,
  );

  const userInitial = (effectiveUser?.display_name?.trim()?.[0] ?? "S").toUpperCase();

  const topBarTitle =
    activeSection === "library"
      ? "My Library"
      : focusedResource?.tool_kind === "practice_exam"
        ? "Practice examination"
        : focusedResource
          ? focusedResource.title
          : isHomepage
            ? "Personal Learning"
            : sessionTitle;

  const renderAttachmentChips = () => {
    if (attachments.length === 0 && !uploadingLabel) return null;
    return (
      <div className="viora-row" style={{ gap: "0.4rem", flexWrap: "wrap" }}>
        {attachments.map((entry) => {
          const att = entry.attachment;
          const unreadable = att.status === "unreadable";
          return (
            <div
              key={att.attachment_id}
              className={`viora-attachment-chip ${entry.included ? "is-active" : ""}`}
            >
              <label className="viora-attachment-toggle">
                <input
                  type="checkbox"
                  checked={entry.included && !unreadable}
                  disabled={unreadable || busy}
                  onChange={() => toggleAttachment(att.attachment_id)}
                />
                <span className="viora-attachment-name" title={att.status_message}>
                  {att.title}
                </span>
              </label>
              <span className="viora-attachment-kind">
                {attachmentKindLabel(att)}
              </span>
              <StatusBadge tone={attachmentTone(att.status)}>
                {attachmentStatusLabel(att.status)}
              </StatusBadge>
              <button
                type="button"
                className="viora-chip-remove"
                aria-label={`Remove ${att.title}`}
                disabled={busy}
                onClick={() => removeAttachment(att.attachment_id)}
              >
                ×
              </button>
            </div>
          );
        })}
        {uploadingLabel && (
          <span className="viora-field-hint" role="status">
            {uploadingLabel}
          </span>
        )}
      </div>
    );
  };

  const renderNoteDrawer = () => {
    if (!showNoteDrawer) return null;
    return (
      <form
        className="viora-note-drawer"
        onSubmit={(e) => void handleAddTextNote(e)}
        style={{ width: "100%", marginTop: "0.45rem" }}
      >
        <input
          className="viora-input"
          aria-label="Note title"
          type="text"
          placeholder="Title (optional, e.g. Integration Notes)"
          value={noteTitle}
          onChange={(e) => setNoteTitle(e.target.value)}
          maxLength={200}
        />
        <textarea
          className="viora-textarea"
          aria-label="Note content"
          rows={3}
          placeholder="Paste notes, definitions, problem statements, or excerpts..."
          value={noteContent}
          onChange={(e) => setNoteContent(e.target.value)}
          required
        />
        <div className="viora-row" style={{ justifyContent: "flex-end" }}>
          <button
            type="button"
            className="viora-btn viora-btn-sm"
            onClick={() => setShowNoteDrawer(false)}
          >
            Cancel
          </button>
          <button
            type="submit"
            className="viora-btn viora-btn-sm viora-btn-primary"
            disabled={!noteContent.trim() || Boolean(uploadingLabel)}
          >
            Attach Text
          </button>
        </div>
      </form>
    );
  };

  return (
    <div className="viora-student-shell">
      <input
        ref={fileInputRef}
        type="file"
        aria-label="Upload study material"
        accept=".pdf,.txt,.md,.csv,.png,.jpg,.jpeg,.webp,application/pdf,text/plain,image/png,image/jpeg,image/webp"
        style={{ display: "none" }}
        onChange={(e) => void handleFileSelected(e)}
      />

      {/* Single Collapsible Navigation Rail */}
      <aside
        className={`viora-nav-rail ${navCollapsed ? "is-collapsed" : ""} ${mobileNavOpen ? "is-mobile-open" : ""
          }`}
        aria-label="Personal Learning navigation"
      >
        <div className="viora-nav-header">
          {!navCollapsed && (
            <button
              type="button"
              className="viora-nav-brand"
              onClick={handleNewChat}
            >
              <span className="viora-nav-brand-badge" aria-hidden="true">
                V
              </span>
              <span>VIORA</span>
            </button>
          )}
          <button
            type="button"
            className="viora-icon-btn"
            aria-label={navCollapsed ? "Expand navigation" : "Collapse navigation"}
            title={navCollapsed ? "Expand navigation" : "Collapse navigation"}
            onClick={() => {
              if (mobileNavOpen) {
                setMobileNavOpen(false);
              } else {
                setNavCollapsed((prev) => !prev);
              }
            }}
          >
            <SidebarToggleIcon />
          </button>
        </div>

        <button
          type="button"
          className="viora-nav-new-btn"
          onClick={handleNewChat}
          title="Start a new learning session"
        >
          <PlusIcon width={16} height={16} />
          {!navCollapsed && <span>New Learning</span>}
        </button>

        <div className="viora-nav-primary">
          <button
            type="button"
            className={`viora-nav-link ${activeSection === "home" && isHomepage ? "is-active" : ""
              }`}
            onClick={handleNewChat}
            title="Home"
          >
            <HomeIcon />
            {!navCollapsed && <span>Home</span>}
          </button>
          <button
            type="button"
            className={`viora-nav-link ${activeSection === "library" ? "is-active" : ""
              }`}
            onClick={() => {
              setActiveSection("library");
              setMobileNavOpen(false);
            }}
            title="My Library"
          >
            <LibraryIcon />
            {!navCollapsed && <span>My Library</span>}
          </button>
        </div>

        {!navCollapsed && (
          <>
            <div className="viora-nav-section-label">Recent Sessions</div>
            <div className="viora-nav-sessions">
              {loadingHistory && sessions.length === 0 && (
                <p className="viora-field-hint" style={{ padding: "0 0.5rem" }}>
                  Loading sessions...
                </p>
              )}
              {!loadingHistory && sessions.length === 0 && (
                <p className="viora-field-hint" style={{ padding: "0 0.5rem" }}>
                  Your saved sessions will appear here.
                </p>
              )}
              {sessions.map((s) => {
                const isActive =
                  activeSection === "home" && s.session_id === sessionId;
                return (
                  <div
                    key={s.session_id}
                    className={`viora-nav-session-row ${isActive ? "is-active" : ""
                      }`}
                  >
                    {renamingId === s.session_id ? (
                      <form
                        style={{
                          display: "flex",
                          gap: "0.25rem",
                          width: "100%",
                          padding: "0.25rem",
                        }}
                        onSubmit={(e) => {
                          e.preventDefault();
                          void handleRenameSession(s.session_id);
                        }}
                      >
                        <input
                          className="viora-input"
                          aria-label="Rename session title"
                          style={{ padding: "0.25rem 0.45rem", fontSize: "0.8rem" }}
                          value={renameDraft}
                          onChange={(e) => setRenameDraft(e.target.value)}
                          autoFocus
                          maxLength={200}
                        />
                        <button
                          type="submit"
                          className="viora-btn viora-btn-sm viora-btn-primary"
                        >
                          Save
                        </button>
                      </form>
                    ) : (
                      <>
                        <button
                          type="button"
                          className="viora-nav-session-btn"
                          onClick={() => void openSession(s.session_id)}
                          title={s.title}
                        >
                          <ChatBubbleIcon style={{ flexShrink: 0, color: "var(--color-text-muted)" }} />
                          <span className="viora-nav-session-title">
                            {s.title}
                          </span>
                        </button>
                        <div className="viora-nav-session-actions">
                          <button
                            type="button"
                            className="viora-icon-btn"
                            style={{ width: 24, height: 24 }}
                            aria-label="Rename session"
                            title="Rename session"
                            onClick={() => {
                              setRenamingId(s.session_id);
                              setRenameDraft(s.title);
                            }}
                          >
                            <EditIcon width={13} height={13} />
                          </button>
                          <button
                            type="button"
                            className="viora-icon-btn"
                            style={{ width: 24, height: 24 }}
                            aria-label="Delete session"
                            title="Delete session"
                            onClick={() => void handleDeleteSession(s.session_id)}
                          >
                            <TrashIcon width={13} height={13} />
                          </button>
                        </div>
                      </>
                    )}
                  </div>
                );
              })}
            </div>
          </>
        )}

        <div className="viora-nav-footer">
          <button
            type="button"
            className="viora-inst-card"
            onClick={() => onNavigate?.("student-classrooms")}
            title="My Classrooms"
            style={{ marginBottom: "0.4rem" }}
          >
            <LibraryIcon style={{ flexShrink: 0, color: "var(--color-brand-primary)" }} />
            {!navCollapsed && (
              <div style={{ minWidth: 0 }}>
                <div className="viora-inst-card-title">My Classrooms</div>
                <div className="viora-inst-card-sub">Materials &amp; announcements</div>
              </div>
            )}
          </button>

          <button
            type="button"
            className="viora-inst-card"
            onClick={() => onNavigate?.("institution")}
            title={effectiveInst?.name ?? "My Institution"}
          >
            <InstitutionIcon style={{ flexShrink: 0, color: "var(--color-brand-primary)" }} />
            {!navCollapsed && (
              <div style={{ minWidth: 0 }}>
                <div className="viora-inst-card-title">My Institution</div>
                <div className="viora-inst-card-sub is-ellipsis">
                  {effectiveInst?.name ?? "Open Institution"}
                </div>
              </div>
            )}
          </button>

          <div className="viora-account-row">
            <div style={{ display: "flex", alignItems: "center", gap: "0.55rem", minWidth: 0 }}>
              <span className="viora-avatar-circle" aria-hidden="true">
                {userInitial}
              </span>
              {!navCollapsed && (
                <div style={{ minWidth: 0 }}>
                  <div className="viora-account-name">
                    {effectiveUser?.display_name ?? "Student"}
                  </div>
                  <div className="viora-account-sub">Account &amp; settings</div>
                </div>
              )}
            </div>
            {!navCollapsed && (
              <button
                type="button"
                className="viora-icon-btn"
                aria-label="Account and settings"
                aria-expanded={accountMenuOpen}
                onClick={() => setAccountMenuOpen((prev) => !prev)}
              >
                <DotsHorizontalIcon />
              </button>
            )}

            {accountMenuOpen && !navCollapsed && (
              <div className="viora-account-menu" role="menu">
                <div className="viora-account-menu-section">
                  <div className="viora-account-menu-label">Appearance</div>
                  <ThemePreferenceControl />
                </div>
                {institutions.length > 1 && onSelectInstitution && (
                  <div className="viora-account-menu-section">
                    <label
                      htmlFor="student-inst-switch"
                      className="viora-account-menu-label"
                    >
                      Switch Institution
                    </label>
                    <select
                      id="student-inst-switch"
                      className="viora-select"
                      style={{ marginTop: "0.25rem", fontSize: "0.78rem" }}
                      value={effectiveInst?.tenant_id ?? ""}
                      onChange={(e) => {
                        setAccountMenuOpen(false);
                        onSelectInstitution(e.target.value);
                      }}
                    >
                      {institutions.map((inst) => (
                        <option key={inst.tenant_id} value={inst.tenant_id}>
                          {inst.name}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
                <button
                  type="button"
                  className="viora-account-menu-item"
                  onClick={() => {
                    setAccountMenuOpen(false);
                    onNavigate?.("account-password");
                  }}
                >
                  Account &amp; Security
                </button>
                <button
                  type="button"
                  className="viora-account-menu-item is-danger"
                  disabled={authBusy}
                  onClick={() => {
                    setAccountMenuOpen(false);
                    onLogout?.();
                  }}
                >
                  {authBusy ? "Signing out..." : "Sign out"}
                </button>
              </div>
            )}
          </div>
        </div>
      </aside>

      {/* Main Workspace */}
      <main id="main-content" className="viora-workspace-main">
        <header className="viora-workspace-topbar">
          <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", minWidth: 0 }}>
            <button
              type="button"
              className="viora-btn viora-btn-sm viora-mobile-menu-btn"
              onClick={() => setMobileNavOpen((prev) => !prev)}
            >
              Menu
            </button>
            <span className="viora-topbar-title">{topBarTitle}</span>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
            <ThemeToggleButton compact />
            {activeSection === "home" && !isHomepage && !isActiveTimedExam && !studioOpen && (
              <button
                type="button"
                className="viora-btn viora-btn-sm"
                onClick={() => setStudioOpen(true)}
              >
                <StudioSparkIcon /> Study Studio
              </button>
            )}
            <span className="viora-avatar-circle" title={effectiveUser?.display_name ?? "Student"}>
              {userInitial}
            </span>
          </div>
        </header>

        {feedback.actionError && (
          <div style={{ padding: "0.65rem 1.25rem 0" }}>
            {feedback.alerts}
          </div>
        )}

        {/* VIEW 1: My Library */}
        {activeSection === "library" ? (() => {
          const normalizedQuery = libraryQuery.trim().toLowerCase();
          const filteredLibrary = library.filter((item) => {
            if (libraryFilter !== "all" && item.kind !== libraryFilter) {
              return false;
            }
            if (normalizedQuery && !item.title.toLowerCase().includes(normalizedQuery)) {
              return false;
            }
            return true;
          });
          return (
            <div className="viora-library-scroll">
              <div className="viora-library-inner">
                <div className="viora-library-head">
                  <div>
                    <h1 className="viora-library-title">My Library</h1>
                    <p className="viora-field-hint" style={{ marginTop: "0.2rem" }}>
                      Private PDFs, OCR images, and study notes saved to your personal learning workspace.
                    </p>
                  </div>
                  <div className="viora-row" style={{ gap: "0.5rem" }}>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm viora-btn-primary"
                      disabled={Boolean(uploadingLabel)}
                      onClick={() => fileInputRef.current?.click()}
                    >
                      <PlusIcon width={14} height={14} />
                      Upload PDF / Image
                    </button>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      disabled={Boolean(uploadingLabel)}
                      onClick={() => setShowNoteDrawer((prev) => !prev)}
                    >
                      Paste Text Note
                    </button>
                  </div>
                </div>

                {library.length > 0 && (
                  <div className="viora-library-toolbar">
                    <div className="viora-search-box">
                      <SearchIcon />
                      <input
                        type="search"
                        aria-label="Search library materials"
                        className="viora-search-input"
                        placeholder="Search materials by title..."
                        value={libraryQuery}
                        onChange={(e) => setLibraryQuery(e.target.value)}
                      />
                    </div>
                    <div className="viora-filter-pills" role="group" aria-label="Filter library materials">
                      {(
                        [
                          { id: "all", label: `All (${library.length})` },
                          { id: "pdf", label: "PDFs" },
                          { id: "image", label: "Images" },
                          { id: "text", label: "Notes" },
                        ] as const
                      ).map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          className={`viora-filter-pill ${libraryFilter === opt.id ? "is-active" : ""}`}
                          onClick={() => setLibraryFilter(opt.id)}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {uploadingLabel && (
                  <p className="viora-field-hint" role="status">
                    {uploadingLabel}
                  </p>
                )}
                {renderNoteDrawer()}

                {library.length === 0 ? (
                  <div className="viora-state-panel">
                    <h3 className="viora-state-title">Your library is empty</h3>
                    <p className="viora-state-desc">
                      Upload lecture notes, PDFs, or textbook images to study and generate flashcards, notes, and quizzes.
                    </p>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm viora-btn-primary"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      Upload your first material
                    </button>
                  </div>
                ) : filteredLibrary.length === 0 ? (
                  <div className="viora-state-panel">
                    <h3 className="viora-state-title">No matching materials</h3>
                    <p className="viora-state-desc">
                      Try clearing your search or switching the material type filter.
                    </p>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => {
                        setLibraryQuery("");
                        setLibraryFilter("all");
                      }}
                    >
                      Reset filters
                    </button>
                  </div>
                ) : (
                  <div className="viora-library-grid">
                    {filteredLibrary.map((item) => (
                      <div key={item.attachment_id} className="viora-library-card">
                        <div className="viora-library-card-main">
                          <div className="viora-library-card-icon" aria-hidden="true">
                            {item.kind === "pdf" ? (
                              <BookOpenIcon />
                            ) : item.kind === "image" ? (
                              <LayersIcon />
                            ) : (
                              <FileTextIcon />
                            )}
                          </div>
                          <div style={{ minWidth: 0, flex: 1 }}>
                            <div className="viora-library-card-title">{item.title}</div>
                            <div className="viora-row" style={{ gap: "0.4rem", marginTop: "0.3rem", flexWrap: "wrap" }}>
                              <StatusBadge tone="neutral">{attachmentKindLabel(item)}</StatusBadge>
                              <StatusBadge tone={attachmentTone(item.status)}>
                                {attachmentStatusLabel(item.status)}
                              </StatusBadge>
                              <span className="viora-field-hint">
                                {item.page_count} page{item.page_count === 1 ? "" : "s"} ·{" "}
                                {formatShortDate(item.created_at)}
                              </span>
                            </div>
                          </div>
                        </div>
                        <div className="viora-row" style={{ gap: "0.4rem" }}>
                          <button
                            type="button"
                            className="viora-btn viora-btn-sm viora-btn-primary"
                            disabled={item.status === "unreadable"}
                            onClick={() => handleUseLibraryItem(item)}
                          >
                            Use in Session
                          </button>
                          <button
                            type="button"
                            className="viora-icon-btn"
                            aria-label={`Delete ${item.title}`}
                            title="Delete material"
                            onClick={() => void handleDeleteLibraryItem(item.attachment_id)}
                          >
                            <TrashIcon width={14} height={14} />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          );
        })() : focusedResource ? (() => {
          const isFlashcards = focusedResource.tool_kind === "flashcards" && Boolean(focusedResource.flashcards);
          const isNotesArtifact =
            focusedResource.tool_kind === "study_notes" ||
            focusedResource.tool_kind === "academic_insights";
          const noteHeadings = isNotesArtifact ? extractNoteHeadings(focusedResource.content) : [];
          const groupedResSources = groupUniqueSources(focusedResource.sources);

          return (
            /* VIEW 2: Focused Resource / Flashcard Focus Mode */
            <div className={`viora-resource-scroll${isFlashcards ? " is-focus-mode" : ""}`}>
              <div className={`viora-resource-container${isFlashcards ? " is-flashcards" : ""}`}>
                <div className="viora-resource-topbar">
                  <div className="viora-row" style={{ gap: "0.65rem", minWidth: 0 }}>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => setFocusedResourceId(null)}
                    >
                      ‹ Back to learning session
                    </button>
                    {isFlashcards && (
                      <span className="viora-fc-deck-meta" title={focusedResource.title}>
                        <strong className="viora-fc-deck-title">{focusedResource.title}</strong>
                        <span className="viora-field-hint">
                          · {formatResourceScope(focusedResource.source_scope)}
                        </span>
                      </span>
                    )}
                  </div>

                  {!isActiveTimedExam && (
                    isFlashcards ? (
                      <div style={{ position: "relative" }}>
                        <button
                          type="button"
                          className="viora-icon-btn"
                          aria-label="Flashcard deck options"
                          aria-expanded={resourceMenuOpen}
                          onClick={() => setResourceMenuOpen((prev) => !prev)}
                        >
                          <DotsHorizontalIcon />
                        </button>
                        {resourceMenuOpen && (
                          <div className="viora-dropdown-menu" role="menu">
                            <button
                              type="button"
                              className="viora-account-menu-item"
                              disabled={busy || Boolean(generatingTool)}
                              onClick={() => {
                                setResourceMenuOpen(false);
                                void handleCopyResource(focusedResource);
                              }}
                            >
                              {copiedResourceId === focusedResource.resource_id
                                ? "Copied"
                                : "Copy deck"}
                            </button>
                            <button
                              type="button"
                              className="viora-account-menu-item"
                              disabled={busy || Boolean(generatingTool)}
                              onClick={() => {
                                setResourceMenuOpen(false);
                                void handleGenerateResource(focusedResource.tool_kind, {
                                  replaceResourceId: focusedResource.resource_id,
                                  overrideTopic: focusedResource.focus_topic,
                                });
                              }}
                            >
                              Regenerate deck
                            </button>
                            <button
                              type="button"
                              className="viora-account-menu-item is-danger"
                              disabled={busy || Boolean(generatingTool)}
                              onClick={() => {
                                setResourceMenuOpen(false);
                                void handleDeleteResource(focusedResource.resource_id);
                              }}
                            >
                              Delete deck
                            </button>
                          </div>
                        )}
                      </div>
                    ) : (
                      <div className="viora-row" style={{ gap: "0.4rem" }}>
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm"
                          disabled={busy || Boolean(generatingTool)}
                          onClick={() => void handleCopyResource(focusedResource)}
                        >
                          {copiedResourceId === focusedResource.resource_id
                            ? "Copied"
                            : "Copy"}
                        </button>
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm"
                          disabled={busy || Boolean(generatingTool)}
                          onClick={() =>
                            void handleGenerateResource(focusedResource.tool_kind, {
                              replaceResourceId: focusedResource.resource_id,
                              overrideTopic: focusedResource.focus_topic,
                            })
                          }
                        >
                          Regenerate
                        </button>
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm"
                          disabled={busy || Boolean(generatingTool)}
                          onClick={() => void handleDeleteResource(focusedResource.resource_id)}
                        >
                          Delete
                        </button>
                      </div>
                    )
                  )}
                </div>

                {isFlashcards && focusedResource.flashcards ? (
                  <FlashcardDeckViewer
                    resourceId={focusedResource.resource_id}
                    deck={focusedResource.flashcards}
                    sources={focusedResource.sources}
                    busy={busy || Boolean(generatingTool)}
                    onUpdateStatuses={(statuses) =>
                      handleUpdateFlashcards(focusedResource.resource_id, statuses)
                    }
                    onBackToSession={() => setFocusedResourceId(null)}
                    onOpenLibrary={() => {
                      setFocusedResourceId(null);
                      setActiveSection("library");
                    }}
                  />
                ) : (
                  <div className={`viora-resource-card${isNotesArtifact ? " is-notes-doc" : ""}`}>
                    <div className="viora-resource-head">
                      <div>
                        <h2 className="viora-resource-title">{focusedResource.title}</h2>
                        <div className="viora-row" style={{ marginTop: "0.35rem", flexWrap: "wrap" }}>
                          <StatusBadge tone="brand">
                            {resourceKindLabel(focusedResource.tool_kind)}
                          </StatusBadge>
                          <StatusBadge tone="neutral">
                            {formatResourceScope(focusedResource.source_scope)}
                          </StatusBadge>
                          {focusedResource.truncated && (
                            <StatusBadge tone="warning">
                              Incomplete Output (Length Limit)
                            </StatusBadge>
                          )}
                        </div>
                      </div>
                      {isNotesArtifact && (
                        <button
                          type="button"
                          className="viora-btn viora-btn-sm"
                          onClick={() => {
                            exportAcademicPdf({
                              title: focusedResource.title,
                              subtitle: resourceKindLabel(focusedResource.tool_kind),
                              metadata: [
                                { label: "Scope", value: formatResourceScope(focusedResource.source_scope) },
                                { label: "Created", value: new Date(focusedResource.created_at).toLocaleString() },
                              ],
                              bodyHtml: renderMarkdownMathToHtml(focusedResource.content),
                              sources: (focusedResource.sources ?? []).map((s) => ({
                                label: s.title,
                                detail: formatSourcePageLabel(s),
                              })),
                            });
                          }}
                        >
                          Export PDF
                        </button>
                      )}
                    </div>

                    {isNotesArtifact && noteHeadings.length >= 3 && (
                      <div className="viora-notes-toc" aria-label="Note sections">
                        <span className="viora-notes-toc-label">Sections</span>
                        <div className="viora-notes-toc-pills">
                          {noteHeadings.slice(0, 8).map((h) => (
                            <span key={h.id} className="viora-notes-toc-pill">
                              {h.text}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {focusedResource.tool_kind === "mind_map" && focusedResource.mind_map ? (
                      <MindMapViewer graph={focusedResource.mind_map} />
                    ) : focusedResource.tool_kind === "practice_quiz" &&
                      focusedResource.practice_quiz ? (
                      <PracticeQuizViewer
                        quiz={focusedResource.practice_quiz}
                        busy={busy || Boolean(generatingTool)}
                        onSubmitAnswers={(answers) =>
                          handleSubmitQuiz(focusedResource.resource_id, answers)
                        }
                      />
                    ) : focusedResource.tool_kind === "practice_exam" &&
                      focusedResource.practice_exam ? (
                      <PracticeExamViewer
                        exam={focusedResource.practice_exam}
                        busy={busy || Boolean(generatingTool)}
                        onStartExam={() => handleStartExam(focusedResource.resource_id)}
                        onSaveProgress={(attemptId, answers, markedForReview) =>
                          handleSaveExamProgress(
                            focusedResource.resource_id,
                            attemptId,
                            answers,
                            markedForReview,
                          )
                        }
                        onSubmitExam={(attemptId, answers, autoSubmitted) =>
                          handleSubmitExam(
                            focusedResource.resource_id,
                            attemptId,
                            answers,
                            autoSubmitted,
                          )
                        }
                      />
                    ) : (
                      <div className={isNotesArtifact ? "viora-notes-reading" : undefined}>
                        <RichAcademicContent content={focusedResource.content} />
                      </div>
                    )}

                    {groupedResSources.length > 0 && (
                      <div className="viora-sources-box">
                        <span className="viora-sources-label">
                          Referenced Study Materials
                        </span>
                        <div className="viora-sources-list">
                          {groupedResSources.map((src) => (
                            <span
                              key={src.key}
                              className="viora-source-pill"
                              title={src.excerpts[0] ?? `${src.title} (${src.pageLabel})`}
                            >
                              <BookOpenIcon width={12} height={12} />
                              <span>
                                {src.title} · {src.pageLabel}
                              </span>
                              {src.occurrenceCount > 1 && (
                                <span className="viora-source-count">×{src.occurrenceCount}</span>
                              )}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          );
        })() : isHomepage ? (
          /* VIEW 3A: Fresh Login / Empty Welcoming Learning Homepage */
          <div className="viora-home-scroll">
            <div className="viora-home-container">
              <div className="viora-home-hero">
                <div className="viora-home-mark" aria-hidden="true">
                  V
                </div>
                {effectiveUser?.display_name && (
                  <p className="viora-home-greeting">
                    Welcome back, {effectiveUser.display_name.trim().split(/\s+/)[0]}
                  </p>
                )}
                <h1 className="viora-home-title">What are we learning today?</h1>
                <p className="viora-home-subtitle">
                  Understand concepts, explore your materials and build your knowledge.
                </p>
              </div>

              <form className="viora-composer-card" onSubmit={handleSubmit}>
                {renderAttachmentChips()}
                <textarea
                  ref={composerRef}
                  className="viora-composer-textarea"
                  aria-label="Ask anything you want to learn"
                  placeholder="Ask a question, paste a problem, or attach lecture notes..."
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  onKeyDown={handleComposerKeyDown}
                  disabled={busy}
                  rows={2}
                />
                {renderNoteDrawer()}
                <div className="viora-composer-bar">
                  <div className="viora-row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className="viora-attach-pill"
                      disabled={busy || Boolean(uploadingLabel) || attachments.length >= MAX_ATTACHMENTS}
                      onClick={() => fileInputRef.current?.click()}
                    >
                      <PlusIcon width={14} height={14} /> Attach study material
                    </button>
                    <button
                      type="button"
                      className="viora-attach-pill"
                      disabled={busy || Boolean(uploadingLabel) || attachments.length >= MAX_ATTACHMENTS}
                      onClick={() => setShowNoteDrawer((prev) => !prev)}
                    >
                      Paste notes
                    </button>
                    <select
                      aria-label="Response mode"
                      className="viora-select"
                      style={{
                        width: "auto",
                        padding: "0.28rem 0.55rem",
                        fontSize: "0.78rem",
                        borderRadius: 999,
                      }}
                      value={mode}
                      onChange={(e) => setMode(e.target.value as LearningPromptMode)}
                    >
                      <option value="question">Question</option>
                      <option value="explain">Explain</option>
                    </select>
                  </div>

                  <button
                    type="submit"
                    className="viora-send-circle"
                    aria-label="Send message"
                    disabled={!prompt.trim() || busy || Boolean(uploadingLabel)}
                  >
                    <SendArrowIcon width={16} height={16} />
                  </button>
                </div>
              </form>

              <div className="viora-starter-grid is-five">
                <button
                  type="button"
                  className="viora-starter-card"
                  onClick={() => {
                    setMode("explain");
                    setPrompt("Explain the intuition and key steps of ");
                    composerRef.current?.focus();
                  }}
                >
                  <div className="viora-starter-card-head">
                    <span className="viora-starter-dot is-indigo" />
                    <strong className="viora-starter-title">Explain a concept</strong>
                  </div>
                  <span className="viora-starter-desc">Step-by-step clarity</span>
                </button>

                <button
                  type="button"
                  className="viora-starter-card"
                  onClick={() => fileInputRef.current?.click()}
                >
                  <div className="viora-starter-card-head">
                    <span className="viora-starter-dot is-teal" />
                    <strong className="viora-starter-title">Explore materials</strong>
                  </div>
                  <span className="viora-starter-desc">Upload PDF or images</span>
                </button>

                <button
                  type="button"
                  className="viora-starter-card"
                  onClick={() => {
                    setMode("explain");
                    setPrompt("Create structured study notes covering ");
                    composerRef.current?.focus();
                  }}
                >
                  <div className="viora-starter-card-head">
                    <span className="viora-starter-dot is-blue" />
                    <strong className="viora-starter-title">Study notes</strong>
                  </div>
                  <span className="viora-starter-desc">Summarize key ideas</span>
                </button>

                <button
                  type="button"
                  className="viora-starter-card"
                  onClick={() => {
                    setMode("explain");
                    setPrompt("Help me build active-recall flashcards on ");
                    composerRef.current?.focus();
                  }}
                >
                  <div className="viora-starter-card-head">
                    <span className="viora-starter-dot is-amber" />
                    <strong className="viora-starter-title">Create flashcards</strong>
                  </div>
                  <span className="viora-starter-desc">Active recall deck</span>
                </button>

                <button
                  type="button"
                  className="viora-starter-card"
                  onClick={() => {
                    setMode("question");
                    setPrompt("Quiz me with practice questions on ");
                    composerRef.current?.focus();
                  }}
                >
                  <div className="viora-starter-card-head">
                    <span className="viora-starter-dot is-rose" />
                    <strong className="viora-starter-title">Practice quiz</strong>
                  </div>
                  <span className="viora-starter-desc">Test understanding</span>
                </button>
              </div>

              {sessions.length > 0 && (
                <div className="viora-continue-section">
                  <span className="viora-continue-heading">Continue learning</span>
                  <div className="viora-continue-grid">
                    {sessions.slice(0, 4).map((s) => (
                      <button
                        key={s.session_id}
                        type="button"
                        className="viora-continue-card"
                        onClick={() => void openSession(s.session_id)}
                      >
                        <div style={{ minWidth: 0 }}>
                          <div className="viora-continue-title">{s.title}</div>
                          <div className="viora-continue-sub">
                            {formatShortDate(s.updated_at ?? s.created_at)}
                          </div>
                        </div>
                        <span className="viora-continue-arrow" aria-hidden="true">›</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        ) : (
          /* VIEW 3B: Active Learning Session (ChatGPT Conversation + NotebookLM Study Studio) */
          <div className="viora-workspace-body">
            <section className="viora-chat-column" aria-label="Learning conversation">
              <div className="viora-chat-subbar">
                <div className="viora-row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="viora-attach-pill"
                    onClick={() => setMaterialsTrayOpen((prev) => !prev)}
                  >
                    Materials ({attachments.length})
                  </button>
                  <button
                    type="button"
                    className="viora-attach-pill"
                    disabled={Boolean(uploadingLabel) || attachments.length >= MAX_ATTACHMENTS}
                    onClick={() => fileInputRef.current?.click()}
                  >
                    + Upload
                  </button>
                </div>

                <div className="viora-row" style={{ gap: "0.4rem" }}>
                  {sessionId && (
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => {
                        setRenamingId(sessionId);
                        setRenameDraft(sessionTitle);
                      }}
                    >
                      Rename
                    </button>
                  )}
                </div>
              </div>

              {materialsTrayOpen && (
                <div className="viora-materials-tray">
                  {renderAttachmentChips()}
                  <div className="viora-row" style={{ gap: "0.45rem" }}>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => fileInputRef.current?.click()}
                    >
                      Upload PDF / Image
                    </button>
                    <button
                      type="button"
                      className="viora-btn viora-btn-sm"
                      onClick={() => setShowNoteDrawer((prev) => !prev)}
                    >
                      Paste Text Note
                    </button>
                  </div>
                  {renderNoteDrawer()}
                </div>
              )}

              <div
                ref={chatScrollRef}
                className="viora-chat-scroll"
                onScroll={(e) => {
                  const el = e.currentTarget;
                  const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
                  setIsNearBottom(distanceFromBottom < 80);
                }}
              >
                <div className="viora-chat-thread-inner">
                  {messages.map((msg) =>
                    msg.role === "user" ? (
                      <div key={msg.id} className="viora-user-bubble">
                        <div>{msg.content}</div>
                        {msg.attachedTitles && msg.attachedTitles.length > 0 && (
                          <div className="viora-user-bubble-meta">
                            {msg.attachedTitles.join(" · ")}
                          </div>
                        )}
                      </div>
                    ) : (() => {
                      const groupedMsgSources = groupUniqueSources(msg.sources);
                      return (
                        <div key={msg.id} className="viora-assistant-turn">
                          <div className="viora-row" style={{ gap: "0.45rem" }}>
                            <span
                              className="viora-nav-brand-badge"
                              style={{ width: 22, height: 22, fontSize: "0.72rem", borderRadius: 99 }}
                              aria-hidden="true"
                            >
                              V
                            </span>
                            <strong className="viora-assistant-label">VIORA</strong>
                            {msg.truncated && (
                              <StatusBadge tone="warning">Truncated</StatusBadge>
                            )}
                          </div>

                          <RichAcademicContent content={msg.content} />

                          {groupedMsgSources.length > 0 && (
                            <div className="viora-sources-list" style={{ marginTop: "0.2rem" }}>
                              {groupedMsgSources.map((s) => (
                                <span
                                  key={s.key}
                                  className="viora-source-pill"
                                  title={s.excerpts[0] ?? `${s.title} (${s.pageLabel})`}
                                >
                                  <BookOpenIcon width={12} height={12} />
                                  <span>
                                    {s.title} · {s.pageLabel}
                                  </span>
                                  {s.occurrenceCount > 1 && (
                                    <span className="viora-source-count">×{s.occurrenceCount}</span>
                                  )}
                                </span>
                              ))}
                            </div>
                          )}

                          <div className="viora-msg-actions">
                            <button
                              type="button"
                              className="viora-text-action"
                              onClick={() => void handleCopyMessage(msg)}
                            >
                              {copiedMsgId === msg.id ? "Copied" : "Copy"}
                            </button>
                            <span aria-hidden="true">·</span>
                            <button
                              type="button"
                              className="viora-text-action"
                              onClick={() => {
                                exportAcademicPdf({
                                  title: "VIORA Academic Insight",
                                  subtitle: "Personal Learning Insight",
                                  metadata: [
                                    { label: "Exported", value: new Date().toLocaleString() },
                                  ],
                                  bodyHtml: renderMarkdownMathToHtml(msg.content),
                                  sources: (msg.sources ?? []).map((s) => ({
                                    label: s.title,
                                    detail: formatSourcePageLabel(s),
                                  })),
                                });
                              }}
                            >
                              Export PDF
                            </button>
                            <span aria-hidden="true">·</span>
                            <button
                              type="button"
                              className="viora-text-action"
                              disabled={busy}
                              onClick={() =>
                                void submitPrompt(
                                  "Explain the previous answer further with a concrete example.",
                                  "explain",
                                )
                              }
                            >
                              Explain further
                            </button>
                          </div>

                          {msg.followUps && msg.followUps.length > 0 && (
                            <div className="viora-row" style={{ gap: "0.4rem", flexWrap: "wrap" }}>
                              {msg.followUps.map((q) => (
                                <button
                                  key={q}
                                  type="button"
                                  className="viora-attach-pill"
                                  disabled={busy}
                                  onClick={() => void submitPrompt(q, "question")}
                                >
                                  {q}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })(),
                  )}

                  {busy && (
                    <div className="viora-assistant-turn" role="status">
                      <div className="viora-typing-dots">
                        <span className="viora-typing-dot" aria-hidden="true" />
                        <span className="viora-typing-dot" aria-hidden="true" />
                        <span className="viora-typing-dot" aria-hidden="true" />
                        <span>Thinking...</span>
                      </div>
                    </div>
                  )}

                  <div ref={threadEndRef} />
                </div>

                {!isNearBottom && messages.length > 0 && (
                  <button
                    type="button"
                    className="viora-jump-latest"
                    onClick={() => {
                      setIsNearBottom(true);
                      threadEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
                    }}
                  >
                    Jump to latest ↓
                  </button>
                )}
              </div>

              <div className="viora-chat-composer-dock">
                <form
                  className="viora-composer-card viora-chat-composer-inner"
                  onSubmit={handleSubmit}
                >
                  {!materialsTrayOpen && renderAttachmentChips()}
                  <textarea
                    ref={composerRef}
                    className="viora-composer-textarea"
                    aria-label="Ask a follow-up question"
                    placeholder="Ask a follow-up question..."
                    value={prompt}
                    onChange={(e) => setPrompt(e.target.value)}
                    onKeyDown={handleComposerKeyDown}
                    disabled={busy}
                    rows={1}
                  />
                  <div className="viora-composer-bar">
                    <div className="viora-row" style={{ gap: "0.4rem" }}>
                      <button
                        type="button"
                        className="viora-icon-btn"
                        aria-label="Attach study material"
                        title="Attach PDF, image, or text"
                        disabled={busy || Boolean(uploadingLabel) || attachments.length >= MAX_ATTACHMENTS}
                        onClick={() => fileInputRef.current?.click()}
                      >
                        <PlusIcon width={16} height={16} />
                      </button>
                      <select
                        aria-label="Response mode"
                        className="viora-select"
                        style={{
                          width: "auto",
                          padding: "0.22rem 0.5rem",
                          fontSize: "0.76rem",
                          borderRadius: 999,
                        }}
                        value={mode}
                        onChange={(e) => setMode(e.target.value as LearningPromptMode)}
                      >
                        <option value="question">Question</option>
                        <option value="explain">Explain</option>
                      </select>
                    </div>
                    <button
                      type="submit"
                      className="viora-send-circle"
                      aria-label="Send follow-up"
                      disabled={!prompt.trim() || busy || Boolean(uploadingLabel)}
                    >
                      <SendArrowIcon width={16} height={16} />
                    </button>
                  </div>
                </form>
              </div>
            </section>

            {/* Collapsible NotebookLM-inspired Study Studio */}
            {studioOpen && (
              <aside className="viora-studio-panel" aria-label="Study Studio">
                <div className="viora-studio-header">
                  <div>
                    <h2 className="viora-studio-title">Study Studio</h2>
                    <p className="viora-studio-subtitle">Create from this learning session</p>
                  </div>
                  <button
                    type="button"
                    className="viora-icon-btn"
                    aria-label="Collapse Study Studio"
                    onClick={() => setStudioOpen(false)}
                  >
                    <ChevronsRightIcon />
                  </button>
                </div>

                <div className="viora-studio-scroll">
                  <div className="viora-studio-topic-box">
                    <label htmlFor="studio-focus-topic" className="viora-studio-field-label">
                      Focus topic <span className="viora-field-hint">(optional)</span>
                    </label>
                    <input
                      id="studio-focus-topic"
                      className="viora-input"
                      aria-label="Study studio focus topic"
                      type="text"
                      style={{ fontSize: "0.82rem", padding: "0.42rem 0.65rem" }}
                      placeholder="e.g. Backpropagation, Dijkstra, Normalization..."
                      value={toolTopic}
                      onChange={(e) => setToolTopic(e.target.value)}
                    />
                  </div>

                  {generatingTool && (
                    <div className="viora-studio-generating" role="status">
                      <div className="viora-typing-dots">
                        <span className="viora-typing-dot" aria-hidden="true" />
                        <span className="viora-typing-dot" aria-hidden="true" />
                        <span className="viora-typing-dot" aria-hidden="true" />
                        <span style={{ fontSize: "0.8rem" }}>
                          Generating {resourceKindLabel(generatingTool)}...
                        </span>
                      </div>
                    </div>
                  )}

                  <div className="viora-studio-tool-grid">
                    <button
                      type="button"
                      className="viora-studio-tool-card"
                      disabled={!canGenerateResource || busy || Boolean(generatingTool)}
                      onClick={() => void handleGenerateResource("study_notes")}
                    >
                      <span className="viora-studio-icon-badge is-indigo" aria-hidden="true">
                        <FileTextIcon width={15} height={15} />
                      </span>
                      <strong className="viora-studio-card-title">Study Notes</strong>
                      <span className="viora-studio-card-sub">Structured summary</span>
                    </button>

                    <button
                      type="button"
                      className="viora-studio-tool-card"
                      disabled={!canGenerateResource || busy || Boolean(generatingTool)}
                      onClick={() => void handleGenerateResource("academic_insights")}
                    >
                      <span className="viora-studio-icon-badge is-teal" aria-hidden="true">
                        <BookOpenIcon width={15} height={15} />
                      </span>
                      <strong className="viora-studio-card-title">Insights</strong>
                      <span className="viora-studio-card-sub">Key takeaways</span>
                    </button>

                    <button
                      type="button"
                      className="viora-studio-tool-card"
                      disabled={!canGenerateResource || busy || Boolean(generatingTool)}
                      onClick={() => void handleGenerateResource("mind_map")}
                    >
                      <span className="viora-studio-icon-badge is-violet" aria-hidden="true">
                        <LayersIcon width={15} height={15} />
                      </span>
                      <strong className="viora-studio-card-title">Mind Map</strong>
                      <span className="viora-studio-card-sub">Concept hierarchy</span>
                    </button>

                    <button
                      type="button"
                      className="viora-studio-tool-card"
                      disabled={!canGenerateResource || busy || Boolean(generatingTool)}
                      onClick={() => void handleGenerateResource("flashcards")}
                    >
                      <span className="viora-studio-icon-badge is-amber" aria-hidden="true">
                        <FlipIcon width={15} height={15} />
                      </span>
                      <strong className="viora-studio-card-title">Flashcards</strong>
                      <span className="viora-studio-card-sub">Active recall deck</span>
                    </button>

                    <button
                      type="button"
                      className="viora-studio-tool-card"
                      disabled={!canGenerateResource || busy || Boolean(generatingTool)}
                      onClick={() => void handleGenerateResource("practice_quiz")}
                    >
                      <span className="viora-studio-icon-badge is-sky" aria-hidden="true">
                        <HelpCircleIcon width={15} height={15} />
                      </span>
                      <strong className="viora-studio-card-title">Practice Quiz</strong>
                      <span className="viora-studio-card-sub">
                        {quizDifficulty.charAt(0).toUpperCase() + quizDifficulty.slice(1)} checks
                      </span>
                    </button>

                    <button
                      type="button"
                      className="viora-studio-tool-card"
                      disabled={!canGenerateResource || busy || Boolean(generatingTool)}
                      onClick={() => void handleGenerateResource("practice_exam")}
                    >
                      <span className="viora-studio-icon-badge is-rose" aria-hidden="true">
                        <AwardIcon width={15} height={15} />
                      </span>
                      <strong className="viora-studio-card-title">Practice Exam</strong>
                      <span className="viora-studio-card-sub">
                        {examQuestionCount} Qs · {examDurationMinutes}m
                      </span>
                    </button>
                  </div>

                  <div className="viora-studio-settings">
                    <button
                      type="button"
                      className="viora-studio-settings-toggle"
                      aria-expanded={studioSettingsOpen}
                      onClick={() => setStudioSettingsOpen((prev) => !prev)}
                    >
                      <span>Quiz &amp; Exam options</span>
                      <span className="viora-field-hint">
                        {quizDifficulty} · {examQuestionCount} Qs · {examDurationMinutes}m {studioSettingsOpen ? "▴" : "▾"}
                      </span>
                    </button>
                    {studioSettingsOpen && (
                      <div className="viora-studio-settings-body">
                        <div className="viora-studio-setting-field">
                          <label htmlFor="studio-diff-select" className="viora-field-hint">
                            Quiz / Exam difficulty
                          </label>
                          <select
                            id="studio-diff-select"
                            aria-label="Quiz or exam difficulty"
                            className="viora-select"
                            style={{ padding: "0.28rem 0.5rem", fontSize: "0.78rem" }}
                            value={quizDifficulty}
                            onChange={(e) => setQuizDifficulty(e.target.value as QuizDifficulty)}
                          >
                            <option value="easy">Easy</option>
                            <option value="medium">Medium</option>
                            <option value="hard">Hard</option>
                          </select>
                        </div>
                        <div className="viora-studio-setting-row">
                          <div className="viora-studio-setting-field">
                            <label htmlFor="studio-qs-select" className="viora-field-hint">
                              Exam questions
                            </label>
                            <select
                              id="studio-qs-select"
                              aria-label="Practice exam question count"
                              className="viora-select"
                              style={{ padding: "0.28rem 0.5rem", fontSize: "0.78rem" }}
                              value={examQuestionCount}
                              onChange={(e) => setExamQuestionCount(Number(e.target.value))}
                            >
                              <option value={5}>5 Qs</option>
                              <option value={6}>6 Qs</option>
                              <option value={8}>8 Qs</option>
                              <option value={10}>10 Qs</option>
                              <option value={12}>12 Qs</option>
                              <option value={15}>15 Qs</option>
                              <option value={20}>20 Qs</option>
                            </select>
                          </div>
                          <div className="viora-studio-setting-field">
                            <label htmlFor="studio-dur-select" className="viora-field-hint">
                              Exam duration
                            </label>
                            <select
                              id="studio-dur-select"
                              aria-label="Practice exam duration"
                              className="viora-select"
                              style={{ padding: "0.28rem 0.5rem", fontSize: "0.78rem" }}
                              value={examDurationMinutes}
                              onChange={(e) => setExamDurationMinutes(Number(e.target.value))}
                            >
                              <option value={5}>5 min</option>
                              <option value={10}>10 min</option>
                              <option value={15}>15 min</option>
                              <option value={20}>20 min</option>
                              <option value={30}>30 min</option>
                              <option value={45}>45 min</option>
                              <option value={60}>60 min</option>
                            </select>
                          </div>
                        </div>
                      </div>
                    )}
                  </div>

                  <div style={{ display: "grid", gap: "0.5rem" }}>
                    <div className="viora-row" style={{ justifyContent: "space-between" }}>
                      <span className="viora-studio-section-label">
                        Saved Resources{resources.length > 0 ? ` (${resources.length})` : ""}
                      </span>
                    </div>

                    {resources.length === 0 ? (
                      <div className="viora-studio-empty">
                        Generate structured notes, flashcards, mind maps, or practice assessments from this session above.
                      </div>
                    ) : (
                      resources.map((res) => (
                        <button
                          key={res.resource_id}
                          type="button"
                          className="viora-saved-res-card"
                          onClick={() => setFocusedResourceId(res.resource_id)}
                        >
                          <div className="viora-saved-res-left">
                            <span
                              className={`viora-studio-icon-badge is-sm ${
                                res.tool_kind === "flashcards"
                                  ? "is-amber"
                                  : res.tool_kind === "mind_map"
                                    ? "is-violet"
                                    : res.tool_kind === "practice_quiz"
                                      ? "is-sky"
                                      : res.tool_kind === "practice_exam"
                                        ? "is-rose"
                                        : res.tool_kind === "academic_insights"
                                          ? "is-teal"
                                          : "is-indigo"
                              }`}
                              aria-hidden="true"
                            >
                              {res.tool_kind === "flashcards" ? (
                                <FlipIcon width={13} height={13} />
                              ) : res.tool_kind === "mind_map" ? (
                                <LayersIcon width={13} height={13} />
                              ) : res.tool_kind === "practice_quiz" ? (
                                <HelpCircleIcon width={13} height={13} />
                              ) : res.tool_kind === "practice_exam" ? (
                                <AwardIcon width={13} height={13} />
                              ) : res.tool_kind === "academic_insights" ? (
                                <BookOpenIcon width={13} height={13} />
                              ) : (
                                <FileTextIcon width={13} height={13} />
                              )}
                            </span>
                            <div style={{ minWidth: 0 }}>
                              <div className="viora-saved-res-title">{res.title}</div>
                              <div className="viora-saved-res-sub">{resourceMetaSubtitle(res)}</div>
                            </div>
                          </div>
                          <span className="viora-continue-arrow" aria-hidden="true">›</span>
                        </button>
                      ))
                    )}
                  </div>
                </div>
              </aside>
            )}
          </div>
        )}
      </main>
    </div>
  );
}
