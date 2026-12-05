import { Later } from "@/components/later";

export default function Page() {
  return <Later title="Knowledge Base" what={["Browse and search the second brain (semantic search is already in the API)", "Verified / Assumption labels, with one-click confirm", "Founder rules and project notes"]} now={{ label: "See brain events in the Activity Feed", href: "/activity" }} />;
}
