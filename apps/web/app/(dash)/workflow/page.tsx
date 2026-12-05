import { Later } from "@/components/later";

export default function Page() {
  return <Later title="Workflow Engine" what={["Live graph of each request: agents as nodes, handoffs as animated edges", "Moving indicators driven only by real events from the live stream", "Dependencies, parallel steps, errors and execution history", "Editing workflows (last, as its own piece)"]} now={{ label: "Follow a request step by step in the Task Manager", href: "/tasks" }} />;
}
