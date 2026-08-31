import type { ReactElement } from 'react';
import { setTab } from '../store';
import { ChevronRightIcon, GridIcon, SpectrumIcon, TiltIcon } from '../icons';
import type { IconProps } from '../icons';
import './rail.css';

interface Launcher {
  id: string;
  name: string;
  sub: string;
  Icon: (props: IconProps) => ReactElement;
}

const LAUNCHERS: Launcher[] = [
  { id: 'tilt', name: 'Tilt series', sub: 'tracked · teach and correct', Icon: TiltIcon },
  { id: 'point', name: 'Point EDS', sub: 'detect or pick points', Icon: SpectrumIcon },
  { id: 'multi', name: 'Multi-ROI maps', sub: 'detect or pick points', Icon: GridIcon },
];

export default function WorkflowLaunchers() {
  return (
    <>
      {LAUNCHERS.map(({ id, name, sub, Icon }) => (
        <button key={id} type="button" className="launcher" onClick={() => setTab('workflows')}>
          <Icon size={18} />
          <span className="launcher__text">
            <span className="launcher__name">{name}</span>
            <span className="launcher__sub">{sub}</span>
          </span>
          <ChevronRightIcon size={15} className="launcher__chev" />
        </button>
      ))}
    </>
  );
}
