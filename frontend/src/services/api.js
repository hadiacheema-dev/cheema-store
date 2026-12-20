import axios from "axios";
import { presentationData } from "../business";

const api = axios.create({
  baseURL: import.meta.env.MODE === "windows"
    ? window.location.origin
    : import.meta.env.VITE_STORE_API_URL || "http://127.0.0.1:8000",
  headers: {
    "Content-Type": "application/json",
  },
  withCredentials: true,
});

let training = false;
api.interceptors.response.use(response => {
  if (response.config.url === "/system/mode") training = response.data.demo_mode === true;
  return {...response,data:presentationData(response.data,undefined,training || response.headers["x-cheema-training"] === "1")};
}, failure => {
  if (failure.response) failure.response.data = presentationData(failure.response.data);
  if (failure.response?.status === 401 && !/^\/auth\/(?:owner\/|staff\/)?login$/.test(failure.config?.url || "")) {
    window.dispatchEvent(new Event("employee-session-ended"));
  }
  return Promise.reject(failure);
});

export default api;
