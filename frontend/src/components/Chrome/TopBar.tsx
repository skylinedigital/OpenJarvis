import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { Menu, Plus } from 'lucide-react';
import { CloudModelPicker } from '../Chat/CloudModelPicker';
import { ConversationList } from '../Sidebar/ConversationList';
import { ThemeQuickSwitch } from '../ThemeStudio/ThemeStudio';
import { PRIMARY_NAV } from '../nav';
import { logoutOwner } from '../../lib/api';
import { useHostedMode } from '../../lib/hosted';
import { useAppStore } from '../../lib/store';

export function TopBar() {
  const navigate = useNavigate();
  const location = useLocation();
  const hosted = useHostedMode();
  const [chatsOpen, setChatsOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const messages = useAppStore((s) => s.messages);
  const createConversation = useAppStore((s) => s.createConversation);
  const selectedModel = useAppStore((s) => s.selectedModel);

  const newChat = () => {
    if (messages.length === 0) {
      navigate('/');
      return;
    }
    createConversation(selectedModel);
    navigate('/');
  };

  return (
    <header className="oj-topbar oj-chrome relative z-30 shrink-0">
      <button
        type="button"
        className="inline-flex items-center gap-2 px-2 py-1 cursor-pointer shrink-0"
        style={{ color: 'var(--color-text)', background: 'transparent', border: 'none' }}
        onClick={() => setChatsOpen((open) => !open)}
        aria-expanded={chatsOpen}
      >
        <Menu size={16} />
        <span className="oj-wordmark text-sm">OpenJarvis</span>
      </button>
      <nav className="flex items-center gap-1 overflow-x-auto min-w-0" aria-label="Primary">
        {PRIMARY_NAV.map((item) => {
          const active = location.pathname === item.path;
          return (
            <button
              key={item.path}
              type="button"
              aria-current={active ? 'page' : undefined}
              onClick={() => navigate(item.path)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs whitespace-nowrap cursor-pointer shrink-0"
              style={{
                borderRadius: 'var(--oj-radius-sm)',
                border: 'none',
                background: active ? 'var(--color-accent-subtle)' : 'transparent',
                color: active ? 'var(--color-text)' : 'var(--color-text-secondary)',
              }}
            >
              <item.icon size={14} style={active ? { color: 'var(--color-accent)' } : undefined} />
              {item.label}
            </button>
          );
        })}
      </nav>
      <div className="ml-auto flex items-center gap-1 shrink-0 pr-10">
        <CloudModelPicker />
        <button
          type="button"
          title="New chat"
          aria-label="New chat"
          onClick={newChat}
          className="p-2 cursor-pointer"
          style={{ color: 'var(--color-text-secondary)', background: 'transparent', border: 'none' }}
        >
          <Plus size={16} />
        </button>
        <ThemeQuickSwitch />
        {hosted && (
          <button
            type="button"
            className="px-2 text-xs cursor-pointer"
            style={{ color: 'var(--color-text-secondary)', background: 'transparent', border: 'none' }}
            onClick={() => {
              void logoutOwner().finally(() => navigate('/login'));
            }}
          >
            Log out
          </button>
        )}
      </div>
      {chatsOpen && (
        <div
          className="absolute left-2 top-full mt-2 w-72 max-h-80 overflow-hidden flex flex-col z-40"
          style={{
            background: 'var(--color-surface)',
            border: '1px solid var(--color-border)',
            borderRadius: 'var(--oj-radius-md)',
            boxShadow: 'var(--shadow-lg)',
          }}
        >
          <input
            type="text"
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            placeholder="Search chats..."
            className="mx-2 mt-2 mb-1 px-2 py-1.5 text-sm outline-none"
            style={{
              background: 'var(--color-bg)',
              color: 'var(--color-text)',
              border: '1px solid var(--color-border)',
              borderRadius: 'var(--oj-radius-sm)',
            }}
          />
          <div className="overflow-y-auto px-1 pb-2">
            <ConversationList searchQuery={searchQuery} />
          </div>
        </div>
      )}
    </header>
  );
}
