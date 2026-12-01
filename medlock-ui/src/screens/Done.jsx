import Frame from '../components/Frame.jsx'
export default function Done({ onFinish, ...frame }) {
  return <Frame {...frame} onBack={null} title="Check recorded" primary={<button className="btn btn-primary" data-action="reset" onClick={onFinish}>Finish</button>} />
}
