import { StatusLegend } from "../components/Status";

export default function Home() {
  return (
    <section>
      <h1>Home</h1>
      <p className="muted">Nothing to show yet. Once folders are set up, what is sorted and what is left appears here.</p>
      <h2>What the words mean</h2>
      <StatusLegend />
    </section>
  );
}
