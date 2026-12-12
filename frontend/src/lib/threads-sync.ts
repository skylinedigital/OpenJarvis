import type { ChatMessage, Conversation } from '../types';
import {
  appendThreadMessage,
  createThread,
  getThread,
  listThreads,
  type ServerThread,
} from './api';
import { isHostedMode } from './hosted';
import { useAppStore } from './store';

function millis(seconds: number | undefined): number {
  if (!seconds) return Date.now();
  return Math.round(seconds * 1000);
}

export function serverThreadToConversation(thread: ServerThread): Conversation {
  const messages: ChatMessage[] = (thread.messages ?? [])
    .filter((message) => message.role === 'user' || message.role === 'assistant')
    .map((message) => ({
      id: message.id,
      role: message.role as 'user' | 'assistant',
      content: message.content,
      timestamp: millis(message.created_at),
    }));
  return {
    id: thread.id,
    title: thread.title || 'Chat',
    createdAt: millis(thread.created_at),
    updatedAt: millis(thread.updated_at),
    model: thread.model || '',
    messages,
  };
}

export async function syncConversation(conversationId: string): Promise<void> {
  if (!isHostedMode()) return;
  const conversation = useAppStore.getState().conversations.find((item) => item.id === conversationId);
  if (!conversation) return;
  await createThread({
    id: conversation.id,
    title: conversation.title,
    model: conversation.model,
  });
  const remote = await getThread(conversation.id);
  const have = new Set((remote.messages ?? []).map((message) => message.id));
  for (const message of conversation.messages) {
    if (have.has(message.id)) continue;
    await appendThreadMessage(conversation.id, {
      id: message.id,
      role: message.role,
      content: message.content,
      model: conversation.model,
    });
  }
}

export async function hydrateHostedThreads(): Promise<void> {
  if (!isHostedMode()) return;
  const summaries = await listThreads();
  const full = await Promise.all(summaries.map((thread) => getThread(thread.id)));
  useAppStore.getState().replaceServerThreads(full.map(serverThreadToConversation));
}
