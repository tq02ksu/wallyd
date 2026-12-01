// GH-88: the bridge's parallel Safety Word ear must report exactly the fixed
// narrow lexicon, and it must not report a negation/question or repeat the same
// spoken word on every volatile revision. `SafetyWordGate` is extracted verbatim
// from `scripts/mac_speech.swift`, so these assertions run against production
// logic. No microphone, speaker, or camera is touched.
import XCTest
@testable import BridgeCore

final class SafetyWordGateTests: XCTestCase {
    func testLexiconIsTheFixedNarrowList() {
        XCTAssertEqual(
            SafetyWordGate.lexicon,
            ["停", "停下来", "停一下", "停止", "快停", "立即停止", "紧急停止"]
        )
    }

    func testAuthorisedPhrasesMatchAfterNormalisation() {
        for text in ["停", "停止", "停下来", "停一下", "快停", "立即停止", "紧急停止",
                     "  停止。  ", "停下来吧", "停啊", "停呀"] {
            XCTAssertNotNil(SafetyWordGate.classify(text), "expected match: \(text)")
        }
    }

    func testNegationAndQuestionsNeverMatch() {
        for text in ["不要停", "别停", "先别停", "不要停下来", "停止吗", "能不能停", "可以停吗"] {
            XCTAssertNil(SafetyWordGate.classify(text), "must not match: \(text)")
        }
    }

    func testPrefixPollutionAndUnknownTailsNeverMatch() {
        // 末尾只放宽一个语气词，且先剥标点再剥语气词——与 robotd 的归一口径一致。
        // 多语气词或「标点后还有语气词」都不能被归一到词表项。
        for text in ["继续停止", "停止跟随", "停车", "阻止", "待会儿再停吧", "停哦", "停哈",
                     "停吧吧", "停啊吧", "停。吧"] {
            XCTAssertNil(SafetyWordGate.classify(text), "must not match: \(text)")
        }
    }

    func testRepeatedVolatileRevisionsEmitOnceWithinCooldown() {
        var gate = SafetyWordGate(cooldownMs: 1500)
        XCTAssertEqual(gate.observe("停", nowMs: 1000), "停")
        XCTAssertNil(gate.observe("停", nowMs: 1100), "same spoken word must not fire twice")
        XCTAssertNil(gate.observe("停止", nowMs: 1400), "negation-free repeat inside cooldown is deduped")
        XCTAssertNil(gate.observe("停", nowMs: 9000), "an unchanged transcript is still the same spoken word")
        XCTAssertEqual(gate.observe("停止", nowMs: 9500), "停止", "a different phrase after cooldown fires")
    }

    func testNonSafetySpeechIsIgnored() {
        var gate = SafetyWordGate()
        XCTAssertNil(gate.observe("把桌上的杯子拿过来", nowMs: 1000))
        XCTAssertNil(gate.observe("", nowMs: 2000))
    }
}
