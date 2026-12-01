import Frame from '../components/Frame.jsx'
export default function Result({ result, onContinue, onRetry, onReset, ...frame }) {
  const pass = result.verdict === 'pass'
  const air = result.air_detected === true && result.verdict === 'fix'
  const clear = pass || (result.reason_code === 'volume_unverified' && result.air_detected === false)
  const tone = clear ? 'pass' : result.verdict
  const heading = clear ? 'Syringe air check passed' : air ? 'Visible air detected' : tone === 'fix' ? 'Needs adjustment' : 'Couldn’t complete check'
  const detail = clear ? 'No visible air detected.' : tone === 'fix' ? 'Check the syringe and try again.' : 'Check the setup and try again.'
  return <Frame {...frame} onBack={null}
    primary={<button className="btn btn-primary" data-action={pass ? "complete" : "retry"} onClick={pass ? onContinue : onRetry}>{pass ? 'Continue' : 'Check again'}</button>}
    secondary={<button className="btn btn-secondary" data-action="reset" onClick={onReset}>Reset</button>}>
    <div className={`result result-${tone}`} role="status">
      <div className="result-head"><span className="result-symbol" aria-hidden>{clear ? '✓' : tone === 'fix' ? '!' : '↻'}</span><h1 className="result-heading">{heading}</h1></div>
      <p className="result-reason">{detail}</p>
    </div>
  </Frame>
}
