import Frame from '../components/Frame.jsx'
export default function Start({ onBegin, medication, ...frame }) {
  return <Frame {...frame} title={medication} primary={<button className="btn btn-primary" data-action="begin" onClick={onBegin}>Begin</button>}>
    <p className="body-text">Confirm your supplies, follow the preparation steps, then check the syringe.</p>
  </Frame>
}
