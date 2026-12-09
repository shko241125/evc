import {
  AbsoluteFill,
  Easing,
  interpolate,
  useCurrentFrame,
} from "remotion";
import { Caption } from "./Caption";
import { fixed } from "./output";
import { Terminal } from "./Terminal";
import { C, MONO, SANS } from "./theme";

const summary = fixed.find((line) => line.startsWith("evc: ")) ?? "";
// The three lines of shop/report.py that the fix changed.
const CODE = [
  "def load(path):",
  "    with open(path) as f:",
  "        return json.load(f)",
];

export const FixScene: React.FC = () => {
  const frame = useCurrentFrame();
  const code = interpolate(frame, [0, 12], [0, 1], {
    extrapolateRight: "clamp",
  });
  const closing = interpolate(frame, [112, 130], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
    easing: Easing.bezier(0.16, 1, 0.3, 1),
  });
  return (
    <AbsoluteFill style={{ backgroundColor: C.bg }}>
      <div
        style={{
          position: "absolute",
          left: 70,
          right: 70,
          top: 36,
          borderRadius: 14,
          border: `1px solid ${C.border}`,
          backgroundColor: C.panel,
          padding: "18px 26px",
          fontFamily: MONO,
          fontSize: 26,
          lineHeight: 1.5,
          color: C.text,
          whiteSpace: "pre",
          opacity: code,
        }}
      >
        {CODE.map((line, i) => (
          <div key={i} style={{ color: i === 1 ? C.green : C.text }}>
            {line}
          </div>
        ))}
      </div>
      <Terminal
        title="shop — 고친 뒤"
        command="evc check --profile agent"
        lines={["  ⋮", summary]}
        height={206}
        top={200}
        start={24}
        marks={[
          { find: "evc: ok", color: C.green },
          { find: "차단 0", color: C.green },
          { find: "⋮", color: C.dim },
        ]}
      />
      <div
        style={{
          position: "absolute",
          left: 70,
          right: 70,
          top: 428,
          textAlign: "center",
          fontFamily: SANS,
          fontWeight: 700,
          fontSize: 40,
          color: C.text,
          opacity: closing,
          translate: `0px ${interpolate(closing, [0, 1], [16, 0])}px`,
        }}
      >
        Rust도 못 막는 자원 결함 4종 중{" "}
        <span style={{ color: C.green }}>3종을 보고</span>
        <div
          style={{
            marginTop: 8,
            fontFamily: MONO,
            fontWeight: 400,
            fontSize: 28,
            color: C.dim,
          }}
        >
          github.com/shko241125/evc
        </div>
      </div>
      <Caption text="범위 구문으로 닫으면 통과한다" from={40} to={192} />
    </AbsoluteFill>
  );
};
