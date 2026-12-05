import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";

function safeLink(url: string): string {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : "";
  } catch {
    return "";
  }
}

export function MessageContent({ content }: { content: string }) {
  return (
    <div className="message-content">
      <Markdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={safeLink}
        components={{
          a: ({ children, href }) =>
            href ? (
              <a href={href} target="_blank" rel="noopener noreferrer">
                {children}
              </a>
            ) : (
              <>{children}</>
            ),
          img: ({ alt }) => alt ?? "",
        }}
      >
        {content}
      </Markdown>
    </div>
  );
}
