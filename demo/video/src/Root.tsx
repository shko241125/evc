import { Composition, Folder } from "remotion";
import { AgentScene } from "./AgentScene";
import { EvcDemo } from "./EvcDemo";
import { ExceptionScene } from "./ExceptionScene";
import { FixScene } from "./FixScene";
import { LeakScene } from "./LeakScene";
import { OpeningScene } from "./OpeningScene";
import { FPS, HEIGHT, WIDTH } from "./theme";

const size = { width: WIDTH, height: HEIGHT, fps: FPS };

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <Folder name="EvcDemo-Scenes">
        <Composition id="Opening" component={OpeningScene} durationInFrames={150} {...size} />
        <Composition id="Leak" component={LeakScene} durationInFrames={222} {...size} />
        <Composition id="Agent" component={AgentScene} durationInFrames={192} {...size} />
        <Composition id="Exception" component={ExceptionScene} durationInFrames={192} {...size} />
        <Composition id="Fix" component={FixScene} durationInFrames={192} {...size} />
      </Folder>
      <Composition id="EvcDemo" component={EvcDemo} durationInFrames={900} {...size} />
    </>
  );
};
