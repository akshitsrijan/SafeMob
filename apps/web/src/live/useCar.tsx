import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { Health, Telemetry } from "../contract";
import { CarLink, OFF, type Alert, type CarState, type Connection, type LiveHazard } from "./carLink";

export type { Alert, Connection, LiveHazard };
export interface Car {
  connection: Connection;
  telemetry: Telemetry | null;
  health: Health | null;
  alerts: Alert[];
  previewUrl: string | null;
}

const CarContext = createContext<Car>(OFF);
const HazardContext = createContext<LiveHazard[]>(OFF.hazards);

export function CarProvider({ streamUrl, token, children }: { streamUrl: string; token: string; children: ReactNode }) {
  const [state, setState] = useState<CarState>(OFF);
  useEffect(() => {
    const link = new CarLink(streamUrl, token, setState);
    link.start();
    return () => { link.stop(); setState(OFF); };       // nothing of the old car stays on screen
  }, [streamUrl, token]);

  const { connection, telemetry, health, alerts, previewUrl, hazards } = state;
  const car = useMemo(() => ({ connection, telemetry, health, alerts, previewUrl }), [connection, telemetry, health, alerts, previewUrl]);
  return <CarContext value={car}><HazardContext value={hazards}>{children}</HazardContext></CarContext>;
}

export const useCar = (): Car => useContext(CarContext);
/** All hazards of the live stream, also those without an alert. For the map. */
export const useLiveHazards = (): LiveHazard[] => useContext(HazardContext);
