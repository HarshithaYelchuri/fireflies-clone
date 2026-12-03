"use client";

import { Check, Copy, KeyRound, Sparkles, Trash2, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ConfirmDialog } from "@/components/common/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { useResource } from "@/hooks/use-resource";
import { api, MCP_URL } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ApiToken, ApiTokenCreated } from "@/types/api";

import { Panel } from "./panel";

const TOKEN_PLACEHOLDER = "<your-access-token>";

function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setCopied(true);
          setTimeout(() => setCopied(false), 2000);
        } catch {
          toast.error("Couldn't copy. Select the text and copy it manually.");
        }
      }}
    >
      {copied ? <Check /> : <Copy />} {copied ? "Copied" : label}
    </Button>
  );
}

function CodeBlock({ code }: { code: string }) {
  return (
    <div className="relative">
      <pre className="overflow-x-auto rounded-lg bg-gray-900 p-3 pr-24 text-[12.5px] leading-relaxed text-gray-100">
        <code>{code}</code>
      </pre>
      <div className="absolute top-2 right-2">
        <CopyButton value={code} />
      </div>
    </div>
  );
}

function AIStatusPanel() {
  const { data, error } = useResource("ai:status", api.ai.status);
  return (
    <Panel title="AI notes" description="What writes the summary, chapters and action items for new meetings, and the prompts for tasks.">
      {error ? (
        <p className="text-sm text-red-600">{error.message}</p>
      ) : !data ? (
        <Skeleton className="h-12" />
      ) : data.notes_engine === "gemini" ? (
        <div className="flex gap-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-brand-50 text-brand-600">
            <Sparkles className="size-4" />
          </span>
          <div className="text-sm">
            <p className="font-medium text-gray-900">
              Google Gemini <span className="font-normal text-gray-500">({data.model})</span>
            </p>
            <p className="mt-0.5 text-gray-500">
              Transcripts are sent to the Gemini API to write notes and prompts. If Gemini is unavailable, the built-in
              summarizer takes over so nothing breaks.
            </p>
          </div>
        </div>
      ) : (
        <div className="flex gap-3">
          <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-gray-100 text-gray-500">
            <Sparkles className="size-4" />
          </span>
          <div className="text-sm">
            <p className="font-medium text-gray-900">Built-in summarizer</p>
            <p className="mt-0.5 text-gray-500">
              The server has no Gemini API key, so notes come from the built-in summarizer. Set{" "}
              <code className="rounded bg-gray-100 px-1 py-0.5 text-xs">GEMINI_API_KEY</code> on the backend to switch to Gemini.
            </p>
          </div>
        </div>
      )}
    </Panel>
  );
}

function TokenRow({ token, onRevoked }: { token: ApiToken; onRevoked: (id: number) => void }) {
  const [confirming, setConfirming] = useState(false);
  return (
    <li className="flex items-center gap-3 py-2.5">
      <KeyRound className="size-4 shrink-0 text-gray-400" />
      <div className="min-w-0 flex-1 text-sm">
        <p className="truncate font-medium text-gray-900">
          {token.name} <span className="font-mono text-xs font-normal text-gray-400">{token.prefix}…</span>
        </p>
        <p className="text-xs text-gray-500">
          Created {formatDate(token.created_at)} · {token.last_used_at ? `last used ${formatDate(token.last_used_at)}` : "never used"}
        </p>
      </div>
      <Button variant="ghost" size="sm" className="text-red-600 hover:text-red-700" onClick={() => setConfirming(true)}>
        <Trash2 /> Revoke
      </Button>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Revoke "${token.name}"?`}
        description="Anything using this token (such as Claude) loses access straight away."
        confirmLabel="Revoke token"
        onConfirm={async () => {
          try {
            await api.tokens.remove(token.id);
            onRevoked(token.id);
            toast.success("Token revoked");
          } catch (error) {
            toast.error((error as Error).message);
            throw error;
          }
        }}
      />
    </li>
  );
}

function ConnectClaudePanel() {
  const tokens = useResource("tokens", api.tokens.list);
  const [name, setName] = useState("Claude");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<ApiTokenCreated | null>(null);
  const [client, setClient] = useState<"code" | "desktop">("code");
  const token = created?.token ?? TOKEN_PLACEHOLDER;

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    setCreating(true);
    try {
      const result = await api.tokens.create(name.trim() || "Claude");
      setCreated(result);
      tokens.mutate((list) => [result, ...list]);
    } catch (error) {
      toast.error((error as Error).message);
    } finally {
      setCreating(false);
    }
  };

  const snippets = {
    code: `claude mcp add --transport http hersheys-ai ${MCP_URL} --header "Authorization: Bearer ${token}"`,
    desktop: JSON.stringify(
      {
        mcpServers: {
          "hersheys-ai": {
            command: "npx",
            args: ["-y", "mcp-remote", MCP_URL, "--header", "Authorization:${HERSHEYS_AUTH}"],
            env: { HERSHEYS_AUTH: `Bearer ${token}` },
          },
        },
      },
      null,
      2,
    ),
  };

  return (
    <Panel
      title="Connect Claude (MCP)"
      description="Let Claude read your meetings and tasks, write task briefs and mark tasks done, through the Model Context Protocol."
    >
      <div className="grid gap-6">
        <div className="grid gap-1.5">
          <Label>Server URL</Label>
          <div className="flex gap-2">
            <Input readOnly value={MCP_URL} className="h-9 font-mono text-xs" onFocus={(e) => e.target.select()} />
            <CopyButton value={MCP_URL} />
          </div>
        </div>

        <section className="grid gap-2">
          <h3 className="text-sm font-semibold text-gray-900">1. Create an access token</h3>
          <form onSubmit={create} className="flex max-w-md gap-2">
            <Input
              aria-label="Token name"
              value={name}
              maxLength={80}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Claude Code on my laptop"
              className="h-9"
            />
            <Button type="submit" className="h-9" disabled={creating}>
              {creating ? "Creating…" : "Create token"}
            </Button>
          </form>
          {created && (
            <div className="grid gap-2 rounded-lg bg-amber-50 p-3 ring-1 ring-amber-200">
              <p className="flex items-center gap-1.5 text-sm font-medium text-amber-900">
                <TriangleAlert className="size-4" /> Copy this token now. You won&apos;t be able to see it again.
              </p>
              <div className="flex gap-2">
                <Input readOnly value={created.token} className="h-9 bg-white font-mono text-xs" onFocus={(e) => e.target.select()} />
                <CopyButton value={created.token} />
              </div>
            </div>
          )}
        </section>

        <section className="grid gap-2">
          <h3 className="text-sm font-semibold text-gray-900">2. Add it to Claude</h3>
          <div className="flex gap-1">
            {(
              [
                ["code", "Claude Code"],
                ["desktop", "Claude Desktop"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                onClick={() => setClient(id)}
                className={cn(
                  "rounded-md px-3 py-1.5 text-sm font-medium",
                  client === id ? "bg-brand-50 text-brand-700 ring-1 ring-brand-100" : "text-gray-600 hover:bg-gray-50",
                )}
              >
                {label}
              </button>
            ))}
          </div>
          <p className="text-sm text-gray-500">
            {client === "code"
              ? "Run this in a terminal:"
              : "Add this to claude_desktop_config.json (Settings → Developer → Edit Config), then restart Claude Desktop. Requires Node.js."}
          </p>
          <CodeBlock code={snippets[client]} />
          {!created && <p className="text-xs text-gray-500">Create a token above and it&apos;s filled in for you.</p>}
        </section>

        <section className="grid gap-2">
          <h3 className="text-sm font-semibold text-gray-900">3. Ask Claude</h3>
          <ul className="grid gap-1.5 text-sm text-gray-600">
            {[
              "What are my open tasks in Hersheys.ai?",
              "Get the brief for my roadmap task and draft it for me.",
              "Summarize last week's engineering standup and list who owns what.",
              "I finished the roadmap update. Mark that task as done.",
            ].map((example) => (
              <li key={example} className="rounded-lg bg-gray-50 px-3 py-2">
                &ldquo;{example}&rdquo;
              </li>
            ))}
          </ul>
        </section>

        <section className="grid gap-1">
          <h3 className="text-sm font-semibold text-gray-900">Your tokens</h3>
          {tokens.error ? (
            <p className="text-sm text-red-600">{tokens.error.message}</p>
          ) : !tokens.data ? (
            <Skeleton className="h-10" />
          ) : tokens.data.length === 0 ? (
            <p className="text-sm text-gray-500">No tokens yet.</p>
          ) : (
            <ul className="divide-y">
              {tokens.data.map((t) => (
                <TokenRow
                  key={t.id}
                  token={t}
                  onRevoked={(id) => {
                    tokens.mutate((list) => list.filter((item) => item.id !== id));
                    if (created?.id === id) setCreated(null);
                  }}
                />
              ))}
            </ul>
          )}
        </section>
      </div>
    </Panel>
  );
}

export function AISettings() {
  return (
    <div className="grid gap-6">
      <AIStatusPanel />
      <ConnectClaudePanel />
    </div>
  );
}
