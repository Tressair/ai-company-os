import { Later } from "@/components/later";

export default function Page() {
  return <Later title="Obsidian Integration" what={["Vault status and last sync", "Sync button (reads notes you edited in Obsidian)", "Recent Decision and Lesson notes"]} now={{ label: "See brain events in the Activity Feed", href: "/activity" }} />;
}
