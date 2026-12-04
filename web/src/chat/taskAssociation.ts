const storageKey = 'thozha-web.chat-task-links.v1';
const maxLinks = 20;
const conversationIdPattern =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const taskIdPattern = /^[0-9a-f]{32}$/;

export type ChatTaskLinks = Record<string, string>;

export function readChatTaskLinks(storage: Storage = localStorage): ChatTaskLinks {
  try {
    const raw: unknown = JSON.parse(storage.getItem(storageKey) ?? '{}');
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
    return Object.fromEntries(
      Object.entries(raw)
        .filter(
          ([conversationId, taskId]) =>
            conversationIdPattern.test(conversationId) &&
            typeof taskId === 'string' &&
            taskIdPattern.test(taskId)
        )
        .slice(-maxLinks)
    );
  } catch {
    return {};
  }
}

export function writeChatTaskLinks(links: ChatTaskLinks, storage: Storage = localStorage) {
  try {
    const valid = Object.fromEntries(
      Object.entries(links)
        .filter(
          ([conversationId, taskId]) =>
            conversationIdPattern.test(conversationId) && taskIdPattern.test(taskId)
        )
        .slice(-maxLinks)
    );
    storage.setItem(storageKey, JSON.stringify(valid));
  } catch {
    // Storage can be unavailable in private or restricted browser contexts.
  }
}

export function isChatConversationId(value: string | null | undefined): value is string {
  return typeof value === 'string' && conversationIdPattern.test(value);
}
