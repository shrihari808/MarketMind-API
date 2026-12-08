import React, { useMemo } from 'react';
import ReactMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { SourceCitation } from '../../types/api';
import { getDomain } from '../../lib/utils';

interface MarkdownRendererProps {
  content: string;
  sources?: SourceCitation[];
  isStreaming?: boolean;
}

export const MarkdownRenderer: React.FC<MarkdownRendererProps> = ({
  content,
  sources = [],
  isStreaming = false,
}) => {
  const processedContent = useMemo(() => {
    if (!content) return '';

    return content.replace(/\[(\d+(?:\s*,\s*\d+)*)\]/g, (_match, idList) => {
      const ids = idList.split(',').map((s: string) => s.trim());
      const links = ids.map((idStr: string) => {
        const idNum = parseInt(idStr, 10);
        const sourceExists = sources.some((s) => s.id === idNum);
        if (sourceExists) {
          return `[cite:${idStr}](cite:${idStr})`;
        }
        return `[${idStr}]`;
      });
      return links.join(' ');
    });
  }, [content, sources]);

  return (
    <div className="relative text-slate-200 text-sm leading-relaxed font-sans max-w-none break-words">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        urlTransform={(url) => (/^cite:\d+$/.test(url) ? url : defaultUrlTransform(url))}
        components={{
          h1: ({ children }) => (
            <h1 className="font-display text-lg sm:text-xl font-bold text-white mt-5 mb-3 pb-2 border-b border-white/[0.08] tracking-tight">
              {children}
            </h1>
          ),
          h2: ({ children }) => (
            <h2 className="font-display text-base sm:text-lg font-bold text-white mt-4 mb-2 tracking-tight">
              {children}
            </h2>
          ),
          h3: ({ children }) => (
            <h3 className="text-sm sm:text-base font-semibold text-slate-100 mt-3 mb-1.5">
              {children}
            </h3>
          ),
          h4: ({ children }) => (
            <h4 className="text-xs sm:text-sm font-semibold text-slate-200 mt-2 mb-1">
              {children}
            </h4>
          ),
          p: ({ children }) => (
            <p className="mb-3 leading-relaxed text-slate-200 last:mb-0">{children}</p>
          ),
          ul: ({ children }) => (
            <ul className="list-disc pl-5 mb-3 space-y-1.5 text-slate-200">{children}</ul>
          ),
          ol: ({ children }) => (
            <ol className="list-decimal pl-5 mb-3 space-y-1.5 text-slate-200">{children}</ol>
          ),
          li: ({ children }) => <li className="leading-relaxed">{children}</li>,
          blockquote: ({ children }) => (
            <blockquote className="border-l-2 border-terminal-accent pl-3.5 py-1.5 my-3 bg-terminal-accent/10 rounded-r-lg text-slate-300 italic">
              {children}
            </blockquote>
          ),
          hr: () => <hr className="border-white/[0.08] my-4" />,
          table: ({ children }) => (
            <div className="overflow-x-auto my-4 rounded-xl border border-white/[0.08]">
              <table className="min-w-full text-left text-xs border-collapse divide-y divide-white/[0.08]">
                {children}
              </table>
            </div>
          ),
          thead: ({ children }) => (
            <thead className="bg-terminal-card text-slate-200 font-semibold">{children}</thead>
          ),
          tbody: ({ children }) => (
            <tbody className="divide-y divide-white/[0.06] bg-terminal-panel/40">{children}</tbody>
          ),
          tr: ({ children }) => (
            <tr className="hover:bg-white/[0.03] transition-colors">{children}</tr>
          ),
          th: ({ children }) => (
            <th className="px-3.5 py-2.5 text-[11px] font-mono uppercase tracking-wider font-semibold text-slate-300 border-b border-white/[0.08]">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="px-3.5 py-2.5 text-xs text-slate-200 tabular-nums">{children}</td>
          ),
          strong: ({ children }) => (
            <strong className="font-semibold text-white">{children}</strong>
          ),
          em: ({ children }) => <em className="text-slate-300 italic">{children}</em>,
          a: ({ href, children }) => {
            if (href?.startsWith('cite:')) {
              const idNum = parseInt(href.replace('cite:', ''), 10);
              const source = sources.find((s) => s.id === idNum);
              if (source) {
                const domain = getDomain(source.url);
                const faviconUrl = `https://www.google.com/s2/favicons?domain=${encodeURIComponent(domain)}&sz=64`;
                const safeSourceUrl = defaultUrlTransform(source.url || '');
                const badgeContent = (
                  <>
                    <img
                      src={faviconUrl}
                      alt={domain}
                      className="w-3.5 h-3.5 object-contain rounded-sm"
                      onError={(e) => {
                        const target = e.currentTarget;
                        target.style.display = 'none';
                        if (target.nextElementSibling) {
                          (target.nextElementSibling as HTMLElement).style.display = 'inline-flex';
                        }
                      }}
                    />
                    <span className="hidden text-[9px] font-mono font-bold text-terminal-accentSoft">
                      {idNum}
                    </span>
                  </>
                );

                if (!safeSourceUrl) {
                  return (
                    <span
                      title={`Source [${idNum}]: ${source.title || domain}`}
                      className="inline-flex items-center justify-center align-middle mx-1 p-0.5 w-5 h-5 rounded-md bg-terminal-card border border-white/[0.1] -translate-y-0.5 shadow-sm"
                    >
                      {badgeContent}
                    </span>
                  );
                }

                return (
                  <a
                    href={safeSourceUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={`Source [${idNum}]: ${source.title || domain}\n${safeSourceUrl}`}
                    className="inline-flex items-center justify-center align-middle mx-1 p-0.5 w-5 h-5 rounded-md bg-terminal-card hover:bg-terminal-panelHover border border-white/[0.1] hover:border-terminal-accent transition -translate-y-0.5 shadow-sm"
                  >
                    {badgeContent}
                  </a>
                );
              }
            }

            if (!href) {
              return <span className="text-slate-300">{children}</span>;
            }

            return (
              <a
                href={href}
                target="_blank"
                rel="noopener noreferrer"
                className="text-terminal-accentLight hover:text-terminal-accentSoft underline underline-offset-2 transition font-medium"
              >
                {children}
              </a>
            );
          },
          code: ({ className, children, ...props }) => {
            const isInline = !className;
            return isInline ? (
              <code
                className="bg-terminal-card text-terminal-accentSoft border border-white/[0.08] px-1.5 py-0.5 rounded font-mono text-xs"
                {...props}
              >
                {children}
              </code>
            ) : (
              <code className="font-mono text-xs text-slate-200" {...props}>
                {children}
              </code>
            );
          },
          pre: ({ children }) => (
            <pre className="bg-terminal-card border border-white/[0.08] rounded-xl p-4 my-3 overflow-x-auto font-mono text-xs text-slate-200">
              {children}
            </pre>
          ),
        }}
      >
        {processedContent}
      </ReactMarkdown>
      {isStreaming && (
        <span className="inline-block w-2 h-4 ml-1 bg-terminal-accent animate-pulse align-middle rounded-sm" />
      )}
    </div>
  );
};
