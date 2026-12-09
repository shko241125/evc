import { linearTiming, TransitionSeries } from "@remotion/transitions";
import { fade } from "@remotion/transitions/fade";
import { AgentScene } from "./AgentScene";
import { ExceptionScene } from "./ExceptionScene";
import { FixScene } from "./FixScene";
import { LeakScene } from "./LeakScene";
import { OpeningScene } from "./OpeningScene";

// 150 + 222 + 192 + 192 + 192 = 948 frames, less four 12-frame fades = 900 (30 s).
export const EvcDemo: React.FC = () => {
  return (
    <TransitionSeries>
      <TransitionSeries.Sequence name="Opening" durationInFrames={150}>
        <OpeningScene />
      </TransitionSeries.Sequence>
      <TransitionSeries.Transition
        presentation={fade()}
        timing={linearTiming({ durationInFrames: 12 })}
      />
      <TransitionSeries.Sequence name="Leak" durationInFrames={222}>
        <LeakScene />
      </TransitionSeries.Sequence>
      <TransitionSeries.Transition
        presentation={fade()}
        timing={linearTiming({ durationInFrames: 12 })}
      />
      <TransitionSeries.Sequence name="Agent" durationInFrames={192}>
        <AgentScene />
      </TransitionSeries.Sequence>
      <TransitionSeries.Transition
        presentation={fade()}
        timing={linearTiming({ durationInFrames: 12 })}
      />
      <TransitionSeries.Sequence name="Exception" durationInFrames={192}>
        <ExceptionScene />
      </TransitionSeries.Sequence>
      <TransitionSeries.Transition
        presentation={fade()}
        timing={linearTiming({ durationInFrames: 12 })}
      />
      <TransitionSeries.Sequence name="Fix" durationInFrames={192}>
        <FixScene />
      </TransitionSeries.Sequence>
    </TransitionSeries>
  );
};
