import React from 'react';
import DecoTopologyView from '../components/DecoTopologyView';
import DecoWiFiConfigEditor from '../components/DecoWiFiConfigEditor';
import '../pages/DecoTopologyPage.css';

/**
 * DecoTopologyPage Component
 * Page for displaying network topology visualization and the WiFi configuration
 */
function DecoTopologyPage() {
  return (
    <div className="deco-topology-page">
      <DecoTopologyView autoRefreshInterval={30000} />
      <DecoWiFiConfigEditor />
    </div>
  );
}

export default DecoTopologyPage;
