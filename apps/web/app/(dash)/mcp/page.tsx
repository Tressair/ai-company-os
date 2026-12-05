import { Later } from "@/components/later";

export default function Page() {
  return <Later title="MCP Integrations" what={["Connected tools and their status", "Which agent may use which tool", "Connection health"]} now={{ label: "Back to the Command Center", href: "/" }} />;
}
