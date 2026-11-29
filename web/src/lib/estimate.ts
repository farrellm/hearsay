// What transcribing a set of episodes will take (design.md §8.4): the server measures the
// real-time factor and the unit rate (the Session status); before it has, Phase 0's T4 numbers.

const PHASE0_REAL_TIME_FACTOR = 12
const T4_UNITS_PER_HOUR = 1.8

export interface Estimate {
  audioSeconds: number
  gpuSeconds: number
  /** Compute units. */
  units: number
  /** Episodes whose feed gives no length, so the estimate leaves them out. */
  unknown: number
}

export function estimate(
  durations: readonly (number | null)[],
  rtf = PHASE0_REAL_TIME_FACTOR,
  unitsPerHour = T4_UNITS_PER_HOUR,
): Estimate {
  let audioSeconds = 0
  let unknown = 0
  for (const d of durations) {
    if (d === null) unknown += 1
    else audioSeconds += d
  }
  const gpuSeconds = audioSeconds / rtf
  return { audioSeconds, gpuSeconds, units: (gpuSeconds / 3600) * unitsPerHour, unknown }
}
