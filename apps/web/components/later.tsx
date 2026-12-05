import Link from "next/link";
import { Card, PageHeader } from "./ui";

/** A section planned for the second pass. Says so plainly instead of showing invented data. */
export function Later({ title, what, now }: { title: string; what: string[]; now?: { label: string; href: string } }) {
  return (
    <>
      <PageHeader title={title} subtitle="Coming in the second pass of the Command Center." />
      <Card>
        <p className="text-sm text-slate-300">This page is not built yet. Planned:</p>
        <ul className="mt-3 space-y-1.5 text-sm text-slate-400">
          {what.map((w) => (
            <li key={w} className="flex gap-2"><span className="mt-2 h-1 w-1 shrink-0 rounded-full bg-cyan-400" />{w}</li>
          ))}
        </ul>
        {now && (
          <Link href={now.href} className="mt-4 inline-block text-sm text-cyan-300 hover:underline">{now.label} →</Link>
        )}
      </Card>
    </>
  );
}
