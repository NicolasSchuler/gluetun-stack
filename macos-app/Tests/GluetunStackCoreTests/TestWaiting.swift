import Foundation

/// Polls `condition` until it holds or `timeout` passes; the caller asserts the outcome.
///
/// Bounded by wall clock rather than by iterations: CI runners can starve the main
/// actor for seconds while other suites run in parallel, so a fixed number of short
/// sleeps expires before the code under test was ever scheduled.
// periphery:ignore:parameters isolation - keeps the condition on the caller's actor
func waitUntil(
    timeout: Duration = .seconds(30),
    isolation: isolated (any Actor)? = #isolation,
    _ condition: () -> Bool
) async {
    let deadline = ContinuousClock.now.advanced(by: timeout)
    while !condition(), ContinuousClock.now < deadline {
        try? await Task.sleep(nanoseconds: 20_000_000)
    }
}
