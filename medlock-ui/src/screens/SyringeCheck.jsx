import Frame from '../components/Frame.jsx'
export default function SyringeCheck({ checking, replay, sampleSelected, onSample, onCheck, ...frame }) {
  return <Frame {...frame} onBack={checking ? null : frame.onBack} backInHeader={replay}
    title={checking ? 'Checking syringe…' : 'Check your syringe'}
    primary={<button className="btn btn-primary" data-action="capture" onClick={onCheck} disabled={checking}>Check syringe</button>}
    secondary={replay && !checking ? <button className="btn btn-secondary" data-action="seat" onClick={onSample}>{sampleSelected ? 'Clear sample' : 'Use sample photo'}</button> : null}>
    {checking ? <div className="checking"><div className="spinner" aria-hidden /><p className="body-text">Hold the syringe still.</p></div> : <p className="body-text">Keep the full syringe barrel visible and hold it still.</p>}
  </Frame>
}
