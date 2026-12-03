"use client";

import { Check, Copy, ExternalLink, RefreshCw, Sparkles } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { ErrorState } from "@/components/common/empty-state";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useResource } from "@/hooks/use-resource";
import { api } from "@/lib/api";
import type { ActionItem, TaskPrompt } from "@/types/api";

/** Assistants that accept a prefilled prompt in the URL. Very long prompts are copied instead. */
const ASSISTANTS = [
  { name: "Claude", url: (prompt: string) => `https://claude.ai/new?q=${encodeURIComponent(prompt)}` },
  { name: "ChatGPT", url: (prompt: string) => `https://chatgpt.com/?q=${encodeURIComponent(prompt)}` },
];
const MAX_URL_LENGTH = 8000;

function PromptEditor({ result, onRegenerate, regenerating }: { result: TaskPrompt; onRegenerate: () => void; regenerating: boolean }) {
  // Editable: people often tweak the prompt before using it. Remounted (keyed) when a new prompt arrives.
  const [text, setText] = useState(result.prompt);
  const [copied, setCopied] = useState(false);
  const tooLong = ASSISTANTS.some((a) => a.url(text).length > MAX_URL_LENGTH);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
      toast.success("Prompt copied", { description: "Paste it into your AI assistant." });
    } catch {
      toast.error("Couldn't copy. Select the text and copy it manually.");
    }
  };

  return (
    <>
      <Textarea
        value={text}
        onChange={(e) => setText(e.target.value)}
        aria-label="Generated prompt"
        className="max-h-[50dvh] min-h-64 overflow-y-auto font-mono text-[13px] leading-relaxed [field-sizing:fixed]"
      />
      <p className="flex items-center gap-1.5 text-xs text-gray-500">
        <Sparkles className="size-3.5 text-brand-500" />
        {result.generated_by === "gemini"
          ? "Written by Gemini from the meeting transcript and notes. You can edit it before using it."
          : "Built from the meeting transcript and notes. AI writing turns on when the server has a Gemini key."}
      </p>
      <DialogFooter className="flex-wrap gap-2 sm:justify-between">
        <Button variant="ghost" onClick={onRegenerate} disabled={regenerating} className="text-gray-600">
          <RefreshCw className={regenerating ? "animate-spin" : undefined} /> Regenerate
        </Button>
        <div className="flex flex-wrap gap-2">
          {ASSISTANTS.map((assistant) => (
            <Button
              key={assistant.name}
              variant="outline"
              nativeButton={false}
              disabled={tooLong}
              render={<a href={tooLong ? undefined : assistant.url(text)} target="_blank" rel="noopener noreferrer" />}
              title={tooLong ? "Too long to open directly. Copy it instead." : `Open in ${assistant.name} with this prompt`}
            >
              <ExternalLink /> {assistant.name}
            </Button>
          ))}
          <Button onClick={copy}>
            {copied ? <Check /> : <Copy />} {copied ? "Copied" : "Copy prompt"}
          </Button>
        </div>
      </DialogFooter>
    </>
  );
}

function PromptBody({ item }: { item: ActionItem }) {
  const { data, error, loading, reload } = useResource(`task-prompt:${item.id}`, () => api.actionItems.prompt(item.id));

  return (
    <div className="grid gap-4">
      <DialogHeader>
        <DialogTitle className="flex items-center gap-2">
          <Sparkles className="size-5 text-brand-500" /> AI prompt for this task
        </DialogTitle>
        <DialogDescription className="line-clamp-2">
          A ready-to-paste prompt for ChatGPT, Claude, Copilot or Gemini with the context from &ldquo;{item.meeting_title}&rdquo;:
          {" "}
          <span className="font-medium text-gray-700">{item.text}</span>
        </DialogDescription>
      </DialogHeader>

      {error ? (
        <ErrorState message={error.message} onRetry={reload} />
      ) : !data ? (
        <div className="grid gap-2" aria-busy="true" aria-label="Writing the prompt">
          <p className="text-sm text-gray-500">Reading the meeting and writing your prompt…</p>
          {[90, 75, 85, 60, 80, 70].map((width, i) => (
            <Skeleton key={i} className="h-4" style={{ width: `${width}%` }} />
          ))}
        </div>
      ) : (
        <PromptEditor key={data.prompt} result={data} onRegenerate={reload} regenerating={loading} />
      )}
    </div>
  );
}

export function TaskPromptDialog({ item, open, onOpenChange }: { item: ActionItem; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92dvh] overflow-y-auto sm:max-w-2xl">{open && <PromptBody item={item} />}</DialogContent>
    </Dialog>
  );
}
