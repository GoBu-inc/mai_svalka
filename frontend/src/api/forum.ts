/**
 * Методы API для форума (`/threads`).
 */
import { request } from "./client";
import { requestWithPow } from "../lib/pow";
import type { CreateThreadInput, Post, Thread } from "./types";

export function getThreads(category?: string, signal?: AbortSignal): Promise<Thread[]> {
  const query = category ? `?category=${encodeURIComponent(category)}` : "";
  return request<Thread[]>(`/threads${query}`, { signal });
}

export function getThread(id: number, signal?: AbortSignal): Promise<Thread> {
  return request<Thread>(`/threads/${id}`, { signal });
}

export function createThread(data: CreateThreadInput, signal?: AbortSignal): Promise<Thread> {
  return requestWithPow<Thread>("/threads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
    signal,
  });
}

export function createPost(
  threadId: number,
  content: string,
  signal?: AbortSignal,
): Promise<Post> {
  return requestWithPow<Post>(`/threads/${threadId}/posts`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
    signal,
  });
}
