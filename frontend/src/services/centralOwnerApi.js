import axios from "axios";
import { presentationData } from "../business";

const api = axios.create({
  baseURL: import.meta.env.MODE === "central"
    ? window.location.origin
    : import.meta.env.VITE_CENTRAL_OWNER_API_URL || "http://127.0.0.1:8242",
  headers: {"Content-Type": "application/json"},
  withCredentials: true,
  timeout: 30000,
});

let training = false;
api.interceptors.response.use(response => {
  if (response.config.url === "/owner/system/mode") training = response.data.training_environment === true;
  return {...response,data:presentationData(response.data,undefined,training || response.headers["x-cheema-training"] === "1")};
});

export default api;
