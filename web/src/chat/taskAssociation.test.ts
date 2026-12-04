import { describe, expect, it } from 'vitest';
import { readChatTaskLinks, writeChatTaskLinks } from './taskAssociation';

function memoryStorage(): Storage {
  const values = new Map<string, string>();
  return {
    get length() {
      return values.size;
    },
    clear: () => values.clear(),
    getItem: key => values.get(key) ?? null,
    key: index => [...values.keys()][index] ?? null,
    removeItem: key => values.delete(key),
    setItem: (key, value) => values.set(key, value),
  } as Storage;
}

const conversation = 'b6b5367b-f2bc-4621-8b90-3d64f14d940d';
const task = 'e9695fc41e3a48baaf52211dd6f92a06';

describe('chat task associations', () => {
  it('persists only validated conversation and task IDs', () => {
    const storage = memoryStorage();
    writeChatTaskLinks(
      {
        [conversation]: task,
        'not-a-conversation': task,
        [conversation + 'x']: task,
      },
      storage
    );
    expect(readChatTaskLinks(storage)).toEqual({ [conversation]: task });
  });

  it('drops malformed or oversized stored values without throwing', () => {
    const storage = memoryStorage();
    storage.setItem(
      'thozha-web.chat-task-links.v1',
      JSON.stringify({
        [conversation]: 'task-from-another-shape',
        [conversation + 'x']: task,
      })
    );
    expect(readChatTaskLinks(storage)).toEqual({});
    storage.setItem('thozha-web.chat-task-links.v1', '{');
    expect(readChatTaskLinks(storage)).toEqual({});
  });
});
