'''
Author: Tara Mishra
email: tpmishra@lbl.gov
Particle Finding Module for the determination of the particles in the HAADF Images.
Various methods are implemented to find the particles in the images.
The available methods are:
1. Adaptive Thresholding
2. Hough Circle Transform
3. Laplacian of Gaussian (LoG) Blob Detection
4. Center of Mass Calculation'''

import cv2
import numpy as np
from scipy.ndimage import center_of_mass, gaussian_laplace,label
from skimage.feature import blob_log

class ParticleFinding:
    def __init__(self, image_array):
        if not isinstance(image_array, np.ndarray):
            raise ValueError("Input must be a NumPy array.")
        
        if len(image_array.shape) != 2:
            raise ValueError("Input image must be a grayscale image.")
        
        self.image = image_array

    def adaptive_thresholding(self, max_value=255, adaptive_method=cv2.ADAPTIVE_THRESH_MEAN_C,
                              threshold_type=cv2.THRESH_BINARY, block_size=11, C=2):
        """
        Apply adaptive thresholding to the image.
        Parameters:
        - max_value: The maximum value to use with the thresholding.
        - adaptive_method: Adaptive method to use (mean or Gaussian).
        - threshold_type: Type of thresholding (binary or binary inverted).
        - block_size: Size of the pixel neighborhood that is used to calculate a threshold value for the pixel.
        - C: Constant subtracted from the mean or weighted mean.
        Returns:
        - thresholded_image: The resulting binary image after adaptive thresholding.
        """
        
        if block_size % 2 == 0 or block_size < 3:
            raise ValueError("block_size must be an odd number and greater than or equal to 3.")
        
        # Check if the image is not in uint8 format
        if self.image.dtype != np.uint8:
            print(f"Warning: Image is of type {self.image.dtype}. Converting to np.uint8.")
            # Normalize the image to the range [0, 255] and convert to uint8
            self.image = cv2.normalize(self.image, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)

        thresholded_image = cv2.adaptiveThreshold(
            self.image, max_value, adaptive_method, threshold_type, block_size, C
        )

        return thresholded_image

    def find_centers_of_mass(self, thresholded_image):
        """
        Find the center of mass for each particle in the thresholded image.

        Parameters:
        - thresholded_image: The binary image obtained after thresholding.

        Returns:
        - centers_of_mass: A list of tuples representing the (x, y) coordinates of the center of mass for each particle.
        """
        # Label connected components
        num_labels, labels_im = cv2.connectedComponents(thresholded_image)

        centers_of_mass = []
        for label in range(1, num_labels):  # Skip the background label 0
            # Create a mask for the current label
            mask = labels_im == label
            
            # Calculate the center of mass
            center = center_of_mass(mask)
            centers_of_mass.append(center)

        return centers_of_mass

    def hough_circle_transform(self, dp=1.0, min_dist=20, param1=50, param2=30, min_radius=0, max_radius=0):
        """
        Detect circles in the image using the Hough Circle Transform.

        Parameters:
        - dp: Inverse ratio of the accumulator resolution to the image resolution.
        - min_dist: Minimum distance between detected centers.
        - param1: Higher threshold for the Canny edge detector.
        - param2: Accumulator threshold for the circle centers at the detection stage.
        - min_radius: Minimum circle radius.
        - max_radius: Maximum circle radius.

        Returns:
        - circles: A list of tuples representing the (x, y, radius) of each detected circle.
        """

        ## Some checks on the input image

        if self.image is None or self.image.size == 0:
            raise ValueError("Image is empty. Please provide a valid image.")
        if self.image.dtype != np.uint8:
            print(f"Warning: Image is of type {self.image.dtype}. Converting to np.uint8.")
            self.image = cv2.normalize(self.image, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)
        if len(self.image.shape) != 2:
            raise ValueError("Image must be a grayscale image with a single channel.")
        
        # Detect circles using Hough Circle Transform
        circles = cv2.HoughCircles(self.image, cv2.HOUGH_GRADIENT, dp=dp, minDist=min_dist,
                                   param1=param1, param2=param2, minRadius=min_radius, maxRadius=max_radius)

        if circles is not None:
            circles = np.round(circles[0, :]).astype("int")
            return [(x, y, r) for x, y, r in circles]
        else:
            return []
        
    def log_blob_detection(self, sigma=1.0, threshold=0.1, min_blob_size=5):
        """
        Detect blobs using the Laplacian of Gaussian (LoG) method.

        Parameters:
        - sigma: Standard deviation for Gaussian kernel.
        - threshold: Threshold to identify significant blobs.
        - min_blob_size: Minimum blob size to consider for detection.

        Returns:
        - blobs: A list of tuples representing the (x, y, radius) of detected blobs.
        """
        # Apply Laplacian of Gaussian
        log_response = gaussian_laplace(self.image, sigma=sigma)
        
        # Square the response to get positive values
        log_response = log_response ** 2
        
        # Threshold the response to find blobs
        binary_blobs = log_response > threshold
        labeled_blobs, num_blobs = label(binary_blobs)
        
        blobs = []
        for blob_index in range(1, num_blobs + 1):
            # Extract blob mask and calculate properties
            blob_mask = (labeled_blobs == blob_index)
            blob_area = np.sum(blob_mask)
            
            if blob_area < min_blob_size:
                continue
            
            # Compute center of mass
            y, x = center_of_mass(blob_mask)
            
            # Approximate radius as mean distance from the center
            radius = np.sqrt(blob_area / np.pi)  # Approximate radius from the area
            
            blobs.append((int(x), int(y), int(radius)))
        
        return blobs
    
    def log_blob_detection(self, min_sigma=1, max_sigma=50, num_sigma=10, threshold=0.2, overlap=0.5):
        """
        Detect blobs using the Laplacian of Gaussian (LoG) method from skimage.

        Parameters:
        - min_sigma: Minimum standard deviation for Gaussian kernel.
        - max_sigma: Maximum standard deviation for Gaussian kernel.
        - num_sigma: Number of intermediate values of standard deviations to consider.
        - threshold: The absolute lower bound for scale space maxima. Local maxima smaller than threshold are ignored.
        - overlap: A value between 0 and 1. If the area of two blobs overlaps by a fraction greater than overlap, the smaller blob is eliminated.

        Returns:
        - blobs: A list of tuples representing the (x, y, radius) of detected blobs.
        """
        blobs = blob_log(self.image, min_sigma=min_sigma, max_sigma=max_sigma, num_sigma=num_sigma,
                         threshold=threshold, overlap=overlap)
        
        # Convert blobs to (x, y, radius) format
        blobs = [(int(y), int(x), int(radius)) for y, x, radius in blobs]
        
        return blobs

# Example usage:
# Assuming `image_array` is a NumPy array representing a grayscale image
# particle_finder = ParticleFinding(image_array)
# thresholded_image = particle_finder.adaptive_thresholding()
# centers_of_mass = particle_finder.find_centers_of_mass(thresholded_image)
# print("Centers of Mass:", centers_of_mass)
# circles = particle_finder.hough_circle_transform()
# print("Detected Circles:", circles)