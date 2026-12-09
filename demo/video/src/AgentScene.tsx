import { AbsoluteFill, Sequence } from "remotion";
import { Caption } from "./Caption";
import { leak_agent, rules } from "./output";
import { Terminal } from "./Terminal";
import { C } from "./theme";

const summary = leak_agent.find((line) => line.startsWith("evc: ")) ?? "";
const check = [leak_agent[0], leak_agent[1], "  ⋮", summary];
const leakRow = rules.find((line) => line.startsWith("leak")) ?? "";
const table = [rules[1], leakRow];

export const AgentScene: React.FC = () => {
  return (
    <AbsoluteFill style={{ backgroundColor: C.bg }}>
      <Terminal
        title="shop — 에이전트가 실행"
        command="evc check --profile agent"
        lines={check}
        height={312}
        top={36}
        marks={[
          { find: "error[C0003]", color: C.red },
          { find: "FAIL", color: C.red },
          { find: "차단 1", color: C.red },
          { find: "⋮", color: C.dim },
        ]}
      />
      <Sequence from={84} layout="none" name="Rules">
        <Terminal
          title="규칙표"
          command="evc rules"
          lines={table}
          height={170}
          top={364}
          start={2}
          marks={[
            { find: "restrict", color: C.yellow },
            { find: "enforce", color: C.red },
            { find: "leak (R2)", color: C.accent },
          ]}
        />
      </Sequence>
      <Caption text="같은 발견이 에이전트에게는 ‘강제’" from={30} to={104} />
      <Caption text="누가 실행하느냐에 따라 단계가 달라진다" from={104} to={192} />
    </AbsoluteFill>
  );
};
