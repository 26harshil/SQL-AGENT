"use client";

import { useEffect, useState } from "react";
import { Check, Copy } from "lucide-react";
import { useTheme } from "next-themes";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

interface CodeBlockProps {
  code: string;
  language?: "sql" | "python" | "json";
  title?: string;
  className?: string;
}

export function CodeBlock({ code, language = "sql", title, className }: CodeBlockProps) {
  const [copied, setCopied] = useState(false);
  const [highlightedHtml, setHighlightedHtml] = useState<string | null>(null);
  const { resolvedTheme } = useTheme();

  useEffect(() => {
    let active = true;
    async function highlight() {
      if (!code) {
        setHighlightedHtml(null);
        return;
      }
      try {
        const { codeToHtml } = await import("shiki");
        const html = await codeToHtml(code, {
          lang: language,
          theme: resolvedTheme === "light" ? "github-light" : "github-dark-default",
        });
        if (active) setHighlightedHtml(html);
      } catch {
        if (active) setHighlightedHtml(null);
      }
    }
    highlight();
    return () => {
      active = false;
    };
  }, [code, language, resolvedTheme]);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className={cn("overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--sidebar)]", className)}>
      <div className="flex items-center justify-between border-b border-[var(--border)] px-3 py-1.5 text-xs text-[var(--text-secondary)]">
        <span className="font-mono uppercase tracking-wider">{title || language}</span>
        <Button variant="ghost" size="sm" onClick={handleCopy} className="h-7 px-2 text-xs">
          {copied ? <Check className="h-3.5 w-3.5 text-[var(--success)]" /> : <Copy className="h-3.5 w-3.5" />}
          <span>{copied ? "Copied" : "Copy"}</span>
        </Button>
      </div>
      <div className="overflow-x-auto p-3 text-xs leading-relaxed">
        {highlightedHtml ? (
          <div className="[&>pre]:!bg-transparent [&>pre]:!p-0 [&>pre]:!m-0 font-mono" dangerouslySetInnerHTML={{ __html: highlightedHtml }} />
        ) : (
          <pre className="font-mono text-[var(--text-main)] whitespace-pre-wrap">{code || "—"}</pre>
        )}
      </div>
    </div>
  );
}
