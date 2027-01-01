import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { claudeLoginApi, type ClaudeLoginResponse } from '../../api/claudeLoginApi';
import { useToastStore } from '../../state/toastStore';
import { ClaudeLoginPanel } from '../ClaudeLoginPanel';

jest.mock('../../api/claudeLoginApi', () => ({
  claudeLoginApi: { read: jest.fn(), start: jest.fn(), submitCode: jest.fn(), cancel: jest.fn() },
}));

jest.mock('../../api/client', () => ({ api: { usage: jest.fn().mockResolvedValue({}) } }));

const api = claudeLoginApi as jest.Mocked<typeof claudeLoginApi>;

function response(over: {
  status?: ClaudeLoginResponse['status'];
  session?: Partial<ClaudeLoginResponse['session']>;
}): ClaudeLoginResponse {
  return {
    status: over.status === undefined ? { logged_in: false, auth_method: 'none', error: null } : over.status,
    session: {
      phase: 'idle',
      manual_url: null,
      error: null,
      started_at: null,
      finished_at: null,
      code_submitted: false,
      ...over.session,
    },
  };
}

const waiting = response({
  status: null,
  session: { phase: 'waiting', manual_url: 'https://claude.com/cai/oauth/authorize?code=true', started_at: 't' },
});

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ClaudeLoginPanel onClose={jest.fn()} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  jest.useRealTimers();
});

beforeEach(() => {
  jest.resetAllMocks();
  useToastStore.setState({ toasts: [] } as never);
});

test('a logged-out login offers to sign in, and starting it shows the fallback link and code field', async () => {
  const user = userEvent.setup();
  api.read.mockResolvedValue(response({}));
  api.start.mockResolvedValue(waiting);
  renderPanel();

  expect(await screen.findByText(/Claude Code is logged out/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Log in with Claude' }));

  expect(api.start).toHaveBeenCalledTimes(1);
  expect(await screen.findByText(/Waiting for you to sign in/)).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Open the sign-in page' })).toHaveAttribute(
    'href',
    'https://claude.com/cai/oauth/authorize?code=true',
  );
  expect(screen.getByRole('button', { name: 'Cancel login' })).toBeInTheDocument();
});

test('a pasted code is submitted with Enter', async () => {
  const user = userEvent.setup();
  api.read.mockResolvedValue(waiting);
  api.submitCode.mockResolvedValue({ ...waiting, session: { ...waiting.session, code_submitted: true } });
  renderPanel();

  const field = await screen.findByLabelText(/Sign-in code/);
  await user.type(field, '  abc#123  {Enter}');

  expect(api.submitCode).toHaveBeenCalledWith('abc#123');
  expect(await screen.findByText(/Code sent/)).toBeInTheDocument();
});

test('a login that finishes while open announces itself', async () => {
  // The finish arrives on the panel's 2s poll, stepped on a faked clock rather
  // than waited for (it was a real 2s inside a 4s findBy budget).
  jest.useFakeTimers();
  api.read.mockResolvedValueOnce(waiting).mockResolvedValue(
    response({ status: { logged_in: true, auth_method: 'claude.ai', error: null }, session: { phase: 'succeeded' } }),
  );
  renderPanel();
  await screen.findByText(/Waiting for you to sign in/);

  await act(async () => {
    await jest.advanceTimersByTimeAsync(2000);
  });
  expect(await screen.findByText(/Claude Code is logged in \(claude.ai\)/)).toBeInTheDocument();
  await waitFor(() =>
    expect(useToastStore.getState().toasts.some((t) => t.message === 'Claude Code is logged in.')).toBe(true),
  );
  expect(screen.getByRole('button', { name: 'Log in again' })).toBeInTheDocument();
});

test('a failed login and an unreadable status are both shown, not read as logged out', async () => {
  api.read.mockResolvedValue(
    response({
      status: { logged_in: null, auth_method: null, error: 'The `claude` CLI is not installed on this machine.' },
      session: { phase: 'failed', error: 'Login did not complete (exit 1).' },
    }),
  );
  renderPanel();

  const alerts = await screen.findAllByRole('alert');
  expect(alerts.map((a) => a.textContent)).toEqual([
    'Login failed: Login did not complete (exit 1).',
    'The `claude` CLI is not installed on this machine.',
  ]);
  expect(screen.queryByText(/logged out/)).not.toBeInTheDocument();
});

test('a failed status read is an error', async () => {
  api.read.mockRejectedValue(new Error('boom'));
  renderPanel();
  expect(await screen.findByRole('alert')).toHaveTextContent("The Claude login didn’t load");
});
